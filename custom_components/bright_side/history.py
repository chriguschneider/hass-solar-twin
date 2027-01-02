"""The history of the plant: its store and the commands around it (ADR-0014).

Kept for every local day is what the forecast said the evening before, hour by
hour, and what every panel delivered. It has a store of its own beside the
learned data and the arrangement, so none of them overwrites another.

The energies come from the hourly statistics of Home Assistant. The last days
are read every night and after a start, older ones when an administrator asks.
Older days teach the shade of every panel as well, once (ADR-0004). Only when
that administrator agrees to it, old weather forecasts are fetched from
Open-Meteo and the yield is calculated from them.

The same file keeps what house, grid and battery did on every day (ADR-0015),
and what the suggestion of a day would have brought (ADR-0016);
``house_energy.py`` reads both.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from itertools import groupby
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .card import _units, async_announce, loaded_entry
from .const import (
    CONF_BATTERY_SOC,
    CONF_FORECAST_SOURCE,
    CONF_POWER,
    CONF_PV_INPUT,
    CONF_TEMPERATURE,
    CURTAILED_SOC,
    DOMAIN,
    SOURCE_NONE,
    SUBENTRY_SURFACE,
)
from .coordinator import LIGHT_MODEL
from .engine.compare import Compared, Comparisons, Held
from .engine.energy_days import DayEnergy, EnergyDays
from .engine.forecast import Step, dark, forecast, split
from .engine.history import KEEP, History, evening_hours, measured_days
from .engine.plant import Readings
from .engine.score import Day as ScoredDay
from .engine.shade_history import PastHour, ShadeHistory
from .engine.shading import ShadingMap
from .panels import PANEL_ENTITY, PANEL_ID, panels_of
from .sources import (
    SourceError,
    SourceNotCovered,
    SourceRateLimited,
    SourceUnavailable,
    open_meteo_past,
)

if TYPE_CHECKING:
    from .coordinator import IntegrationConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# The file of a large plant has 500 KB, and the forecast changes every hour.
SAVE_DELAY = timedelta(hours=1)

# Days that are read without being asked for.
RECENT = 35
# Of those, the days whose house, grid and battery are read by themselves, as
# long as there are statistics of five minutes (ADR-0015). Older ones come with
# a fetch of the past.
RECENT_DAYS = 7
# After the end of the last hour of a day; its mean is there within a minute.
READ_DELAY = timedelta(minutes=30)
# Days per query: a month of 60 panels has 43 000 rows.
QUERY_DAYS = 7
# For the recorder to catch up after a pause, before the days are read.
CATCH_UP = timedelta(hours=1)

# In the file beside the days: for every panel whose past is not to be learned
# (again), what its shading rests on. The maps themselves hold no dates.
_SHADE = "shade"
# The days of house, grid and battery, and the sensors they rest on. Beside the
# others: an earlier version does not read them, and takes nothing for damaged.
_ENERGY = "energy"
_ENERGY_RESTS_ON = "energy_rests_on"
# The sensors with which a fetch got through the older days, so that the page
# does not offer again what their statistics do not have.
_ENERGY_FETCHED = "energy_fetched"
# The days of which the suggestion is compared with what happened.
_COMPARE = "compare"


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.history")


def _sensors(entry: IntegrationConfigEntry) -> dict[str, str]:
    """The power sensor of every panel; a surface with one sensor is one panel."""
    sensors: dict[str, str] = {}
    for owner, subentry in entry.subentries.items():
        if subentry.subentry_type != SUBENTRY_SURFACE:
            continue
        panels = panels_of(subentry.data)
        sensors |= {p[PANEL_ID]: p[PANEL_ENTITY] for p in panels}
        if not panels and (power := subentry.data.get(CONF_POWER)):
            sensors[owner] = power
    return sensors


def _readable(day: date) -> datetime:
    """When the statistics of a local day are complete.

    They are made for the hours of UTC. Where the clocks differ from it by half
    an hour, the last hour of a day ends half an hour after midnight.
    """
    end = dt_util.start_of_local_day(day + timedelta(days=1)).astimezone(UTC)
    hour = end.replace(minute=0, second=0, microsecond=0)
    if hour < end:
        hour += timedelta(hours=1)
    return hour + READ_DELAY


def _last_readable(now: datetime) -> date:
    """The last local day that is over and has all of its statistics."""
    day = dt_util.as_local(now).date() - timedelta(days=1)
    return day if _readable(day) <= now else day - timedelta(days=1)


def _spans(days: Sequence[date]) -> Iterator[tuple[date, date]]:
    """First and last of the days that follow each other, a few at a time."""
    days = sorted(days)
    first = 0
    for n in range(1, len(days) + 1):
        if (
            n == len(days)
            or n - first == QUERY_DAYS
            or days[n] - days[n - 1] > timedelta(days=1)
        ):
            yield days[first], days[n - 1]
            first = n


def _read(
    hass: HomeAssistant,
    start: datetime,
    end: datetime,
    sensors: Mapping[str, str],
    zone: tzinfo,
) -> dict[str, dict[str, int]]:
    """Energy of every panel by day; runs in the executor of the recorder."""
    # Here, so that nothing of the recorder is loaded where there is none.
    from homeassistant.components.recorder.statistics import statistics_during_period

    # Never the period "day": its mean leaves out the hours without a value, and
    # panels are silent at night.
    rows = statistics_during_period(
        hass, start, end, set(sensors.values()), "hour", {"power": "W"}, {"mean"}
    )
    return measured_days(rows, sensors, zone)


@dataclass(frozen=True)
class _PastSensors:
    """The sensors that tell what an hour of the past was like."""

    surfaces: dict[str, str]
    panels: dict[str, str]
    ambient: str | None
    pv_input: str | None
    # Only with all sensors the check for a throttled inverter needs.
    battery: str | None

    @property
    def all(self) -> set[str]:
        """Every one of them that is configured."""
        others = (self.ambient, self.pv_input, self.battery)
        return {
            *self.surfaces.values(),
            *self.panels.values(),
            *(sensor for sensor in others if sensor),
        }


def _read_hours(
    hass: HomeAssistant,
    start: datetime,
    end: datetime,
    sensors: _PastSensors,
    zone: tzinfo,
) -> list[PastHour]:
    """What the plant measured hour by hour; runs in the executor of the recorder."""
    from homeassistant.components.recorder.statistics import statistics_during_period

    rows = statistics_during_period(
        hass,
        start,
        end,
        sensors.all,
        "hour",
        {"power": "W", "temperature": "°C"},
        {"mean", "max"},
    )
    means: dict[float, dict[str, float]] = {}
    for sensor, hours in rows.items():
        for row in hours:
            if (mean := row.get("mean")) is not None:
                means.setdefault(row["start"], {})[sensor] = mean
    full = {
        row["start"]
        for row in rows.get(sensors.battery or "", ())
        if (most := row.get("max")) is not None and most >= CURTAILED_SOC
    }
    return [
        PastHour(
            start=datetime.fromtimestamp(at, UTC),
            day=datetime.fromtimestamp(at, zone).date().isoformat(),
            readings=Readings(
                surfaces={s: mean.get(e) for s, e in sensors.surfaces.items()},
                panels={p: mean.get(e) for p, e in sensors.panels.items()},
                ambient=mean.get(sensors.ambient or ""),
                curtailed=at in full,
            ),
            pv_input=mean.get(sensors.pv_input or ""),
        )
        for at, mean in sorted(means.items())
    ]


def _utc_days(
    first: date, last: date, latitude: float, longitude: float
) -> tuple[date, date]:
    """First and last day of UTC to ask for, for these local days.

    The same dates, unless that would miss daylight: far from Greenwich a local
    day begins or ends in daylight of the UTC day before or after.
    """
    hour = timedelta(hours=1)
    start = dt_util.start_of_local_day(first).astimezone(UTC)
    end = dt_util.start_of_local_day(last + timedelta(days=1)).astimezone(UTC)
    # The first value is the hour that ends at midnight, the last one of 23:00.
    low = datetime.combine(first, time(), UTC) - hour
    high = datetime.combine(last, time(23), UTC)
    if start < low and not dark(start, low, latitude, longitude):
        first -= timedelta(days=1)
    if end > high and not dark(high, end, latitude, longitude):
        last += timedelta(days=1)
    return first, last


def _reason(err: Exception) -> str:
    """What the page is told about a failed request."""
    match err:
        case SourceRateLimited():
            return "limit"
        case SourceUnavailable():
            return "offline"
        case SourceNotCovered():
            return "not_covered"
    return "unknown"


@dataclass
class Fetch:
    """How far the fetch of older days is."""

    running: bool = False
    # The month it is at, as 2026-06.
    month: str | None = None
    # Months it is through with, of how many. A month counts once for the
    # panels, and once more each when house, grid and battery are read for it,
    # when shade is learned from it and when a forecast is fetched for it.
    done: int = 0
    of: int = 0
    # offline, limit, not_covered or unknown.
    error: str | None = None
    # Whether it got through all of them; not when it was stopped.
    finished: bool = False


def _restored(
    stored: Mapping[str, Any], units: set[str]
) -> tuple[History, dict[str, Any], int, bool]:
    """Read the file and retire the panels that were removed since."""
    history, damaged = History.from_dict(stored)
    marks = stored.get(_SHADE, {})
    if not isinstance(marks, dict):
        marks = {}
    # The map of a removed panel is gone as well. A surface that gets its single
    # sensor back later starts without one and may learn its past again.
    shade = {unit: mark for unit, mark in marks.items() if unit in units}
    return history, shade, damaged, history.retire(units)


def _energies(stored: Mapping[str, Any]) -> tuple[EnergyDays, int]:
    return EnergyDays.from_dict(stored.get(_ENERGY))


def _comparisons(stored: Mapping[str, Any]) -> tuple[Comparisons, int]:
    return Comparisons.from_dict(stored.get(_COMPARE))


class PlantHistory:
    """Keeps the history of one plant on disk and fills it with the energies."""

    def __init__(self, hass: HomeAssistant, entry: IntegrationConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._store = _store(hass, entry.entry_id)
        self.days = History()
        self._shade: dict[str, Any] = {}
        self.energies = EnergyDays()
        self.energy_rests_on: Any = None
        self.energy_fetched: Any = None
        self.compared = Comparisons()
        # Whether anything changed since the start, and whether a write is due.
        self._changed = False
        self._save_due = False
        self._closed = False
        self.fetch = Fetch()
        self._stop_fetch = False
        # Whether an administrator agreed to old forecasts, for this run only.
        self._forecasts = False
        # Home Assistant has started; nothing is read before.
        self._started = asyncio.Event()
        # One query at a time, also when the night falls into a fetch.
        self._reading = asyncio.Lock()
        self._next_read: CALLBACK_TYPE | None = None
        # Whether the current run of failures has been logged as a warning.
        self._warned = False
        # Also called when the setup fails. Without it the write that is due
        # would come an hour later, over the file of the next attempt.
        entry.async_on_unload(self._async_close)

    async def async_load(self) -> None:
        """Read the file; one that cannot be read must not stop the plant."""
        try:
            stored = await self._store.async_load()
            if stored is None:
                return
            units = set(_units(self._entry).values())
            (
                self.days,
                self._shade,
                damaged,
                retired,
            ) = await self._hass.async_add_executor_job(_restored, stored, units)
            self.energies, lost = await self._hass.async_add_executor_job(
                _energies, stored
            )
            self.compared, wrong = await self._hass.async_add_executor_job(
                _comparisons, stored
            )
            lost += wrong
            self.energy_rests_on = stored.get(_ENERGY_RESTS_ON)
            self.energy_fetched = stored.get(_ENERGY_FETCHED)
        except Exception:
            # Neither the error nor the content: users attach logs to issues.
            _LOGGER.warning("Stored history not readable, it starts empty")
            return
        if damaged or lost:
            _LOGGER.warning("Stored history: %d damaged days left out", damaged + lost)
        if retired:
            self._async_schedule_save()

    @callback
    def async_predict(self, steps: Sequence[Step], today: date) -> None:
        """Keep the forecast of tomorrow; the last one before midnight counts."""
        tomorrow = today + timedelta(days=1)
        config = self._hass.config
        hours = evening_hours(
            steps,
            dt_util.start_of_local_day(tomorrow),
            dt_util.start_of_local_day(tomorrow + timedelta(days=1)),
            config.latitude,
            config.longitude,
        )
        if hours is not None and self.days.predict(
            tomorrow.isoformat(), hours, today.isoformat()
        ):
            self._async_schedule_save()

    @callback
    def _async_schedule_save(self) -> None:
        """Write in an hour, with everything that changes until then.

        Not asked again while a write is due: ``async_delay_save`` starts over
        with every call. It also writes when Home Assistant stops.
        """
        self._changed = True
        if self._save_due or self._closed:
            return
        self._save_due = True
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY.total_seconds())

    @callback
    def _data_to_save(self) -> dict[str, Any]:
        self._save_due = False
        # Only when there is one: an earlier version does not know it.
        data = self.days.as_dict()
        if self._shade:
            data[_SHADE] = dict(self._shade)
        if len(self.energies):
            data[_ENERGY] = self.energies.as_dict()
            data[_ENERGY_RESTS_ON] = self.energy_rests_on
        if self.energy_fetched is not None:
            data[_ENERGY_FETCHED] = self.energy_fetched
        if self.compared:
            data[_COMPARE] = self.compared.as_dict()
        return data

    @callback
    def async_keep_energy(self, day: date, value: DayEnergy) -> bool:
        """Keep what house, grid and battery did on a day that is over.

        Returns whether that changed anything.
        """
        today = dt_util.now().date().isoformat()
        if self._closed or not self.energies.put(day.isoformat(), value, today):
            return False
        self._async_schedule_save()
        return True

    @callback
    def async_energy_rests_on(self, sensors: Any) -> None:
        """Remember the sensors, to notice when they are others."""
        if not self._closed and self.energy_rests_on != sensors:
            self.energy_rests_on = sensors
            self._async_schedule_save()

    async def async_hold(self, day: date, held: Held | None) -> None:
        """Watch a day for the comparison, with its suggestion once there is one.

        Written at once: it has to be what was said before the day was known, also
        after a restart.
        """
        if not self._closed and self.compared.hold(day.isoformat(), held):
            self._changed = True
            await self._async_save_now()

    @callback
    def async_compared(self, day: date, value: Compared | None) -> None:
        """Keep what came of a watched day; None when it could not be compared."""
        if not self._closed:
            today = dt_util.now().date().isoformat()
            self.compared.settle(day.isoformat(), value, today)
            self._async_schedule_save()

    async def _async_close(self) -> None:
        """Write what is not written yet; nothing is written after this.

        Also after everything was written: that write may still be running, and
        the next setup would read half a file.
        """
        self._closed = True
        if self._next_read is not None:
            self._next_read()
            self._next_read = None
        if self._changed:
            await self._store.async_save(self._data_to_save())

    # --- Energies from the statistics of Home Assistant ---------------------

    @property
    def available(self) -> bool:
        """Whether there are statistics to read at all."""
        return "recorder" in self._hass.config.components

    async def async_missing(self) -> list[str]:
        """Panels whose sensor has no statistics, and so no past."""
        sensors = _sensors(self._entry)
        without = await self.async_without_statistics(set(sensors.values()))
        return [unit for unit, sensor in sensors.items() if sensor in without]

    async def async_without_statistics(self, sensors: set[str]) -> set[str]:
        """Those of the sensors that have no statistics.

        Nobody is accused while Home Assistant starts: a sensor that is not
        there yet looks the same.
        """
        if not sensors or not self.available or not self._started.is_set():
            return set()
        from homeassistant.components.recorder.statistics import (
            async_list_statistic_ids,
        )

        try:
            listed = await async_list_statistic_ids(self._hass, sensors)
        except Exception as err:
            # The stored days can be shown all the same.
            self._log_failure(err)
            return set()
        # A sensor that counts has sums, no means.
        known = {s["statistic_id"] for s in listed if s["mean_type"]}
        return sensors - known

    async def async_query[*Ts, T](
        self, query: Callable[[HomeAssistant, *Ts], T], *args: *Ts
    ) -> T:
        """Ask the recorder, one question at a time."""
        async with self._reading:
            return await get_instance(self._hass).async_add_executor_job(
                query, self._hass, *args
            )

    @callback
    def async_start(self) -> None:
        """Read the last days once Home Assistant has started, then every night."""
        self._entry.async_on_unload(
            async_at_started(self._hass, self._async_hass_started)
        )

    @callback
    def _async_hass_started(self, _hass: HomeAssistant) -> None:
        self._started.set()
        if self.available:
            self._async_read_recent()

    @callback
    def _async_read_recent(self, _now: datetime | None = None) -> None:
        """Read what is missing of the last days, and again when the next is over."""
        now = dt_util.utcnow()
        self._next_read = async_track_point_in_utc_time(
            self._hass,
            HassJob(self._async_read_recent, cancel_on_shutdown=True),
            _readable(_last_readable(now) + timedelta(days=1)),
        )
        self._entry.async_create_background_task(
            self._hass, self._async_recent(), f"{DOMAIN} history"
        )

    async def _async_recent(self) -> None:
        try:
            await self._async_caught_up()
            last = _last_readable(dt_util.utcnow())
            await self._async_read([last - timedelta(days=n) for n in range(RECENT)])
        except Exception as err:
            self._log_failure(err)
            return
        await self._entry.runtime_data.energy.async_read_recent()

    async def _async_caught_up(self) -> None:
        """Wait until the recorder has made the statistics of the time before.

        After a pause it makes up for the missing ones once Home Assistant has
        started. A day read before that would lack hours, and stay that way.
        """
        recorder = get_instance(self._hass)
        async with asyncio.timeout(CATCH_UP.total_seconds()):
            await recorder.async_recorder_ready.wait()
            await recorder.async_block_till_done()

    async def _async_read(self, days: Sequence[date]) -> bool:
        """Read those of the days that are missing; whether that brought any."""
        changed = False
        async with self._reading:
            missing = [
                day for day in days if self.days.day(day.isoformat()).measured is None
            ]
            for first, last in _spans(missing):
                read = await get_instance(self._hass).async_add_executor_job(
                    _read,
                    self._hass,
                    dt_util.start_of_local_day(first),
                    dt_util.start_of_local_day(last + timedelta(days=1)),
                    _sensors(self._entry),
                    dt_util.get_default_time_zone(),
                )
                if self._closed:
                    return False
                today = dt_util.now().date().isoformat()
                for day, panels in read.items():
                    if self.days.measure(day, panels, today):
                        changed = True
                        self._async_schedule_save()
        self._warned = False
        return changed

    def _log_failure(self, err: Exception) -> None:
        """Say once that reading fails, without what a foreign error may carry."""
        log = _LOGGER.debug if self._warned else _LOGGER.warning
        self._warned = True
        log("Statistics of the panels not read: %s", type(err).__name__)

    @callback
    def async_fetch(self, forecasts: bool) -> None:
        """Fetch the older days; one that runs already goes on, also after a stop.

        With ``forecasts`` the old weather forecasts too. The last call decides
        about them, also for a run that goes on: nothing is asked for that this
        administrator did not agree to.
        """
        self._stop_fetch = False
        self._forecasts = forecasts
        if self.fetch.running:
            return
        self.fetch = Fetch(running=True)
        self._entry.async_create_background_task(
            self._hass, self._async_fetch(self.fetch), f"{DOMAIN} history fetch"
        )

    @callback
    def async_stop_fetch(self) -> None:
        """End the fetch after the month it is in."""
        self._stop_fetch = True

    async def _async_fetch(self, fetch: Fetch) -> None:
        """Read month by month, the newest first, and save after every one."""
        try:
            await self._started.wait()
            await self._async_caught_up()
            last = _last_readable(dt_util.utcnow())
            first = date(dt_util.now().year - 2, 1, 1)
            days = [last - timedelta(days=n) for n in range((last - first).days + 1)]
            months = [
                (month, list(group))
                for month, group in groupby(days, lambda day: f"{day:%Y-%m}")
            ]
            fetch.of = len(months)
            for month, group in months:
                if self._stop_fetch:
                    return
                fetch.month = month
                if await self._async_read(group):
                    await self._async_save_now()
                fetch.done += 1
            # Shade before the forecasts, which are calculated with it.
            fetch.finished = (
                await self._async_energies(fetch, months)
                and await self._async_learn_shade(fetch, months)
                and (
                    not self._forecasts or await self._async_forecasts(fetch, months)
                )
            )
        except Exception as err:
            fetch.error = "unknown"
            self._log_failure(err)
        finally:
            fetch.running = False
            fetch.month = None

    # --- House, grid and battery (ADR-0015) ---------------------------------

    def _without_energy(self, days: Iterable[date]) -> Iterator[date]:
        """Measured ones of the days without energies that the night leaves."""
        newest = _last_readable(dt_util.utcnow()) - timedelta(days=RECENT_DAYS)
        return (
            day
            for day in days
            if day <= newest
            and day.isoformat() not in self.energies
            and self.days.day(day.isoformat()).measured is not None
        )

    @property
    def energy_to_fetch(self) -> bool:
        """Whether a fetch could still add house, grid or battery to a day."""
        sensors = self._entry.runtime_data.energy.sensors
        if not sensors.any or not self.available:
            return False
        if self.energy_fetched == sensors.signature:
            return False
        first = date(dt_util.now().year - 2, 1, 1).isoformat()
        stored = self.days.as_dict()["days"]
        days = (date.fromisoformat(day) for day in stored if day >= first)
        return next(self._without_energy(days), None) is not None

    async def _async_energies(
        self, fetch: Fetch, months: Sequence[tuple[str, Sequence[date]]]
    ) -> bool:
        """Read house, grid and battery of the older days; whether it got through."""
        energy = self._entry.runtime_data.energy
        if not energy.sensors.any:
            return True
        asked = []
        for month, days in months:
            if missing := list(self._without_energy(days)):
                asked.append((month, missing))
            await asyncio.sleep(0)
        fetch.of += len(asked)
        for month, days in asked:
            if self._stop_fetch:
                return False
            fetch.month = month
            if await energy.async_read_past(days):
                await self._async_save_now()
            fetch.done += 1
        if not self._closed and self.energy_fetched != energy.sensors.signature:
            self.energy_fetched = energy.sensors.signature
            self._async_schedule_save()
            await self._async_save_now()
        return True

    # --- Shade from the same statistics (ADR-0004) --------------------------

    def _rests_on(self) -> dict[str, dict[str, Any]]:
        """What the shading of every panel rests on, as it is configured now."""
        plant = self._entry.runtime_data.coordinator.plant
        learned_with = plant.learned_with()
        keys = ("azimuth", "tilt", "unit_peak", "efficiency")
        # With another light model the maps start over (coordinator.py), and a
        # panel may learn its past again.
        return {
            unit: {
                "light_model": LIGHT_MODEL,
                **{key: learned_with[surface.id][key] for key in keys},
            }
            for surface in plant.surfaces
            for unit in surface.units
        }

    def _not_learned(self) -> list[str]:
        """The panels whose past may still be learned."""
        rests_on = self._rests_on()
        return [unit for unit, now in rests_on.items() if self._shade.get(unit) != now]

    async def async_leave_past(self, unit: str) -> None:
        """Never learn the past of a panel again: somebody threw it away.

        Unless the surface changes. Written at once, like the map.
        """
        self._shade[unit] = self._rests_on()[unit]
        self._async_schedule_save()
        if not self._closed:
            await self._async_save_now()

    def _past_sensors(self) -> _PastSensors:
        options = self._entry.options
        surfaces, panels = {}, {}
        for owner, subentry in self._entry.subentries.items():
            if subentry.subentry_type != SUBENTRY_SURFACE:
                continue
            if power := subentry.data.get(CONF_POWER):
                surfaces[owner] = power
            panels |= {p[PANEL_ID]: p[PANEL_ENTITY] for p in panels_of(subentry.data)}
        watched = self._entry.runtime_data.coordinator.watches_curtailment
        return _PastSensors(
            surfaces=surfaces,
            panels=panels,
            ambient=options.get(CONF_TEMPERATURE),
            pv_input=options.get(CONF_PV_INPUT),
            battery=options[CONF_BATTERY_SOC] if watched else None,
        )

    async def _async_learn_shade(
        self, fetch: Fetch, months: Sequence[tuple[str, Sequence[date]]]
    ) -> bool:
        """Learn the shade from the time before the plant; whether it got through.

        From the day on which the entry was created the panels are measured
        live, and the maps cannot tell whether they know a day already. The
        maps of the plant are only touched at the end, so a run that is stopped
        leaves nothing behind and the next one starts over.
        """
        if not (units := self._not_learned()):
            return True
        created = dt_util.as_local(self._entry.created_at).date()
        asked = []
        for month, days in reversed(months):
            known = [
                day
                for day in days
                if day < created and self.days.day(day.isoformat()).measured is not None
            ]
            if known:
                asked.append((month, known))
            await asyncio.sleep(0)
        fetch.of += len(asked)
        config = self._hass.config
        surfaces = self._entry.runtime_data.coordinator.plant.surfaces
        past = ShadeHistory(surfaces, units, config.latitude, config.longitude)
        sensors = self._past_sensors()
        for month, days in asked:
            if self._stop_fetch:
                return False
            fetch.month = month
            for first, last in _spans(days):
                async with self._reading:
                    hours = await get_instance(self._hass).async_add_executor_job(
                        _read_hours,
                        self._hass,
                        dt_util.start_of_local_day(first),
                        dt_util.start_of_local_day(last + timedelta(days=1)),
                        sensors,
                        dt_util.get_default_time_zone(),
                    )
                await self._hass.async_add_executor_job(past.learn, hours)
            fetch.done += 1
        return await self._async_add_past(past.maps)

    async def _async_add_past(self, past: Mapping[str, ShadingMap]) -> bool:
        """Put what was learned from the past before what was learned live."""
        # While it unloads, the maps may have been written for the last time.
        if self._entry.state is not ConfigEntryState.LOADED:
            return False
        coordinator = self._entry.runtime_data.coordinator
        rests_on = self._rests_on()
        # Asked again: somebody may have pressed "Learn again" meanwhile. From
        # here to the marks nothing waits, so no measurement comes in between.
        learned = [unit for unit in self._not_learned() if unit in past]
        for unit in learned:
            coordinator.plant.shading[unit].add_past(past[unit])
            self._shade[unit] = rests_on[unit]
        if learned:
            self._async_schedule_save()
            # The maps first: should the power fail in between, the past can be
            # learned again. The other way round it would be lost for good.
            await asyncio.shield(self._hass.async_create_task(coordinator.async_save()))
            await self._async_save_now()
            async_announce(self._hass)
        return True

    # --- Old weather forecasts (ADR-0014) -----------------------------------

    @property
    def source(self) -> str:
        """The weather source of the plant; it decides about the model."""
        return self._entry.options.get(CONF_FORECAST_SOURCE, SOURCE_NONE)

    def _without_forecast(self, days: Sequence[date]) -> list[date]:
        """The measured ones of the days that could still get a forecast.

        Not those of which the hit rate kept the sum from before the history:
        that forecast was really made.
        """
        first = open_meteo_past.FIRST_DAY.get(self.source, date.min)
        scored = self._entry.runtime_data.coordinator.scorecard.days
        found = []
        for day in days:
            known = self.days.day(day.isoformat())
            if (
                day >= first
                and known.measured is not None
                and known.forecast is None
                and _promised(scored.get(day.isoformat())) is None
            ):
                found.append(day)
        return found

    async def _async_forecasts(
        self, fetch: Fetch, months: Sequence[tuple[str, Sequence[date]]]
    ) -> bool:
        """Fetch month by month what is missing; whether it got through."""
        asked = []
        for month, days in months:
            if self._without_forecast(days):
                asked.append((month, days))
            await asyncio.sleep(0)
        fetch.of += len(asked)
        try:
            for month, days in asked:
                if self._stop_fetch:
                    return False
                if not self._forecasts:
                    fetch.of = fetch.done
                    break
                fetch.month = month
                await self._async_recalculate(days)
                fetch.done += 1
        except Exception as err:
            fetch.error = _reason(err)
            # Ours carry neither the address nor the location, others may.
            told = str(err) if isinstance(err, SourceError) else type(err).__name__
            _LOGGER.warning("Past forecasts not fetched: %s", told)
            return False
        return True

    async def _async_recalculate(self, days: Sequence[date]) -> None:
        """What the forecasts of a month would have promised, newest day first."""
        config = self._hass.config
        place = config.latitude, config.longitude
        # Always the whole month: which days are missing is nobody's business.
        intervals = await open_meteo_past.async_fetch(
            async_get_clientsession(self._hass),
            *place,
            self.source,
            *_utc_days(days[-1], days[0], *place),
        )
        # On the loop, where the measurement writes the shading maps.
        plant = self._entry.runtime_data.coordinator.plant
        changed = False
        for day in self._without_forecast(days):
            if self._closed:
                return
            start = dt_util.start_of_local_day(day)
            end = dt_util.start_of_local_day(day + timedelta(days=1))
            light = [i for i in intervals if i.end > start and i.start < end]
            steps = forecast(plant, split(light, *place), *place)
            hours = evening_hours(steps, start, end, *place)
            today = dt_util.now().date().isoformat()
            if hours is not None and self.days.recalculate(
                day.isoformat(), hours, today
            ):
                changed = True
                self._async_schedule_save()
            # A day of a large plant takes a while; let the others in between.
            await asyncio.sleep(0)
        if changed and not self._closed:
            await self._async_save_now()

    async def _async_save_now(self) -> None:
        """Write without waiting for the hour.

        Shielded: a write that is cut off goes on in its thread without holding
        the lock of the store, and could end after the last one on unload.
        """
        await asyncio.shield(
            self._hass.async_create_task(self._store.async_save(self._data_to_save()))
        )


async def async_remove(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the history of an entry that is removed."""
    await _store(hass, entry_id).async_remove()


@callback
def async_register(hass: HomeAssistant) -> None:
    """Answer the commands, once per Home Assistant run."""
    websocket_api.async_register_command(hass, _ws_history)
    websocket_api.async_register_command(hass, _ws_fetch)


def _promised(day: ScoredDay | None) -> int | None:
    """The forecast of the plant as the hit rate keeps it, in Wh (ADR-0009)."""
    if day is None:
        return None
    known = [forecast for forecast, _ in day.surfaces.values() if forecast is not None]
    return round(sum(known)) if known else None


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/history",
        vol.Optional("entry_id"): cv.string,
        vol.Optional("start"): cv.date,
        vol.Optional("end"): cv.date,
    }
)
@websocket_api.async_response
async def _ws_history(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Forecast and measured energy of a period of local days, in Wh.

    Both ends belong to it. Without ``end`` it lasts until today, without
    ``start`` it is that one day, and a single day comes with its hours.
    ``statistics`` says whether there are any to read, and which panels have
    none.
    """
    if (entry := loaded_entry(hass, connection, msg)) is None:
        return
    end = msg.get("end", dt_util.now().date())
    start = msg.get("start", end)
    if not 0 <= (end - start).days < KEEP:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            f"Expected a period of 1 to {KEEP} days",
        )
        return
    plant_history = entry.runtime_data.history
    history = plant_history.days
    # Days from before the history have the sum of their surfaces at least.
    scored = entry.runtime_data.coordinator.scorecard.days
    firsts = [day for day, value in scored.items() if _promised(value) is not None]
    if history.first is not None:
        firsts.append(history.first)

    dates = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    period = {day: history.day(day) for day in map(date.isoformat, dates)}
    sums: dict[str, list[int]] = {}
    for value in period.values():
        for unit, wh in value.panels.items():
            total = sums.setdefault(unit, [0, 0])
            total[0] += wh
            total[1] += 1
    result: dict[str, Any] = {
        "first": min(firsts, default=None),
        "days": [
            {
                "day": day,
                "measured": value.measured,
                "forecast": (
                    _promised(scored.get(day))
                    if value.forecast is None
                    else sum(value.forecast)
                ),
                "recalculated": value.recalculated,
            }
            for day, value in period.items()
        ],
        "panels": [
            {
                "surface": surface,
                "panel": label,
                "wh": sums[unit][0],
                "days": sums[unit][1],
            }
            for (surface, label), unit in _units(entry).items()
            if unit in sums
        ],
    }
    if start == end:
        result["hours"] = {"forecast": period[start.isoformat()].forecast}
    result["statistics"] = {
        "available": plant_history.available,
        "missing": await plant_history.async_missing(),
    }
    result["fetch"] = asdict(plant_history.fetch)
    # Whether the fetch has house, grid or battery left to add.
    result["energy_to_fetch"] = plant_history.energy_to_fetch
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/history/fetch",
        vol.Required("entry_id"): cv.string,
        # Old weather forecasts as well. The rounded location goes to Open-Meteo
        # for that, so the page asks before every run (ADR-0014).
        vol.Optional("forecasts", default=False): bool,
        vol.Optional("stop", default=False): bool,
    }
)
@callback
def _ws_fetch(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Fetch the days before the last ones, or stop that; answers how far it is."""
    if (entry := loaded_entry(hass, connection, msg)) is None:
        return
    history = entry.runtime_data.history
    if msg["stop"]:
        history.async_stop_fetch()
    elif not history.available:
        connection.send_error(
            msg["id"], "no_recorder", "Home Assistant keeps no statistics"
        )
        return
    elif msg["forecasts"] and history.source == SOURCE_NONE:
        connection.send_error(msg["id"], "no_source", "No weather source is chosen")
        return
    else:
        history.async_fetch(msg["forecasts"])
    connection.send_result(msg["id"], asdict(history.fetch))
