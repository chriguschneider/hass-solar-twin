"""House, grid, battery and money, and the command that tells the page (ADR-0015).

``bright_side/energy`` answers everybody who may read the page; its tab *Energy*
shows it. Power is in W, energy in
Wh, money in ``currency``, a price per kWh, a charge in percent, a time in ISO
8601. Nothing is negative but prices, ``saved`` and what rests on them. **Every
part and every value is null while it is not known**, never 0::

    set          what is set up: {house: "sensor" | "calculated" | null,
                 grid, battery, percent, capacity, reserve: bool,
                 buy, sell: "number" | "sensor" | null,
                 plant_cost: bool, plant_since: date | null}
    missing      parts that are set up and say nothing right now: any of sun,
                 house, grid, battery, percent, capacity, reserve, buy, sell
    late         parts with a value that is older than 15 minutes
    statistics   {available: bool, missing: [parts whose sensor keeps none, so
                 they have no past]}
    currency     as Home Assistant calls it
    now          FLOW in W, and {percent, capacity (Wh), reserve (percent), buy,
                 sell}
    today        the day so far, null without statistics:
                 {hours: [{start, FLOW in Wh, percent (at its end), buy, sell}],
                 sums: {FLOW, cost, earned, saved}}. The last hour runs: it has
                 what flowed until now.
    expected     until the end of tomorrow, null while the consumption is not set:
                 {hours: [{start, sun, house, percent, imported, exported}] from
                 midnight on. sun is the forecast and house what is usual, for
                 whole hours, also those that are over, to compare with today. The
                 other three begin with the hour that runs, for the rest of it.
                 usual: {today, tomorrow: {weekdays, recent}}, the days it rests
                 on, 0 while the past is not read yet.
                 full_at, empty_at: when the battery is full, or down to its
                 reserve, for the first time; now if it is. Null: not until
                 ``until``.
                 until: how far percent, imported and exported reach, null for
                 not at all.
                 left_over: {today, tomorrow}: exported from now until midnight,
                 and of all tomorrow}
    suggestion   only there in the mode *suggest* (ADR-0016): {state: "suggest" |
                 "leave" | "unknown", missing: null or house | battery | late |
                 prices | forecast | usual | price_history, gain: money,
                 prices (not with "unknown"): "fixed" | "known" | "past" |
                 "mixed", where the prices to come are from, stretches:
                 [{action: "keep" | "sell" | "charge", start, end, energy: Wh}]}.
                 ``set.battery_mode`` is there then too.
    known        what the price sensors name ahead in their attributes (ADR-0016),
                 from the next hour to the end of tomorrow: [{start, buy, sell}],
                 only hours one of them names; a fixed price is filled in. Empty
                 where no list agrees with the state of its sensor.
    period       from start to end, both included, as in ``bright_side/history``:
                 {first: the first day there is, days: [{day, FLOW without sun,
                 cost, earned, saved}] without the days nothing is known of, and
                 with today so far, sums: the same over the days that know it}.
                 A day worked out from hourly means of a sensor for both ways
                 also has rough: true, see ``engine/energy_days.py``
    compared     only there in the mode *suggest* (ADR-0016): the days of the
                 period that were looked at: [{day, gain, actual, alone,
                 suggested}]. gain is money, what following the suggestion of
                 the day would have brought over leaving the battery alone,
                 negative for less and 0 for next to no difference. The other
                 three are {worth, imported, exported}: money with what was left
                 in the battery, and Wh of the two simulations (``actual`` has
                 none, see ``period``). A day that could not be compared is
                 {day, gain: null}.
    paid_off     null without plant_cost: {cost, brought, days, estimated, share,
                 about}, see ``engine/money.py``

    FLOW         sun, house, imported, exported, charged, discharged, and of
                 house: from_sun, from_battery, from_grid. What these three leave
                 of house nobody can explain.

``sun`` of a past day is ``measured`` in ``bright_side/history``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from .battery_advice import (
    PRICE_DAYS,
    Memo,
    Wanted,
    advice,
    daily_prices,
    priced,
)
from .card import loaded_entry
from .const import (
    BATTERY_SUGGESTS,
    CONF_BATTERY_MODE,
    CONF_ENERGY,
    CONF_PLANT_COST,
    CONF_PLANT_SINCE,
    DOMAIN,
)
from .engine.balance import Flow, total, total_flow
from .engine.compare import Compared, Comparisons, Held, Measured, compare
from .engine.consumption import PAST_DAYS, Hours, Usual, usual
from .engine.energy_days import DayEnergy, EnergyDays
from .engine.history import KEEP, History
from .engine.money import PaidOff, paid_off
from .engine.reserve import Battery, Coming, outlook
from .engine.suggest import SELF, suggest
from .flows import (
    Hour,
    Question,
    Sensors,
    Setting,
    capacity,
    coming_prices,
    flow_now,
    late,
    percent,
    price,
    price_history,
    read_hours,
    reserve,
)
from .history import RECENT_DAYS, _last_readable, _sensors, _spans

if TYPE_CHECKING:
    from .coordinator import IntegrationConfigEntry

_LOGGER = logging.getLogger(__name__)

_HOUR = timedelta(hours=1)
_QUARTER = timedelta(minutes=15)
# Home Assistant makes the statistics of five minutes some ten seconds later.
_FINE = 300
_FINE_READY = 20
_MONEY = ("cost", "earned", "saved")
# Of how a day is put together (``engine/balance.py``). Another number here reads
# the last days anew. 2: what came from the grid is not cut.
_RULES = 2
# The suggestion that holds for a day is the first one in this time after
# midnight.
_HOLD_FROM, _HOLD_UNTIL = timedelta(minutes=5), timedelta(hours=1)
# Of the options of house, grid and battery, those that change nothing about what
# is suggested or compared.
_BESIDE = (CONF_BATTERY_MODE, CONF_PLANT_COST, CONF_PLANT_SINCE)
# What is kept of a day as a number of Wh or of money; not the mark.
_VALUES = tuple(f.name for f in fields(DayEnergy) if f.name != "rough")


@dataclass(frozen=True, slots=True)
class PastDay:
    """A day as the usual consumption and the battery need it."""

    house: Hours
    # The greatest mean of an hour in W, None while there was none.
    charging: float | None
    discharging: float | None


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """What the answer is calculated from, taken on the loop."""

    now: datetime
    zone: tzinfo
    # Midnight of today, tomorrow and the day after, in UTC.
    midnights: tuple[datetime, datetime, datetime]
    sensors: Sensors
    today: Sequence[Hour] | None
    past: Mapping[date, PastDay]
    # Start of a quarter of an hour -> W of the plant.
    sun: Mapping[datetime, float]
    percent: float | None
    capacity: float | None
    reserve: float | None
    days: EnergyDays
    start: date
    end: date
    # None while nothing is to be suggested.
    wanted: Wanted | None = None
    memo: Memo | None = None
    # None while nothing is to be suggested.
    compared: Comparisons | None = None


def _local_day(at: datetime, zone: tzinfo) -> date:
    return at.astimezone(zone).date()


def _read_past(hass: HomeAssistant, ask: Question, zone: tzinfo) -> dict[date, PastDay]:
    """The days of a time by the hour; runs in the executor of the recorder."""
    days: dict[date, list[Hour]] = {}
    for hour in read_hours(hass, ask):
        days.setdefault(_local_day(hour.start, zone), []).append(hour)
    return {day: _past_day(hours, zone) for day, hours in days.items()}


def _past_day(hours: Sequence[Hour], zone: tzinfo) -> PastDay:
    # The hour that comes twice when the clocks go back has two values.
    house: dict[int, list[float]] = {}
    for hour in hours:
        if (wh := hour.flow.house) is not None:
            house.setdefault(hour.start.astimezone(zone).hour, []).append(wh)
    return PastDay(
        house={clock: sum(v) / len(v) for clock, v in house.items()},
        charging=max((h.flow.charged for h in hours if h.flow.charged), default=None),
        discharging=max(
            (h.flow.discharged for h in hours if h.flow.discharged), default=None
        ),
    )


def _sums(hours: Sequence[Hour]) -> dict[str, float | None]:
    """All of a day; money not rounded yet."""
    flows = total_flow(hour.flow for hour in hours)
    return {
        **{f.name: getattr(flows, f.name) for f in fields(Flow)},
        **{name: total(getattr(h.money, name) for h in hours) for name in _MONEY},
    }


def _day_energy(hours: Sequence[Hour]) -> DayEnergy:
    """A day as it is kept: whole Wh and hundredths."""
    values = _sums(hours)
    both_ways = ("imported", "exported", "charged", "discharged")
    rough = any(h.rough for h in hours) and any(
        values[name] is not None for name in both_ways
    )
    return DayEnergy(
        rough=1 if rough else None,
        **{
            name: None
            if (value := values[name]) is None
            else round(value * 100 if name in _MONEY else value)
            for name in _VALUES
        },
    )


def _read_days(
    hass: HomeAssistant, ask: Question, zone: tzinfo
) -> dict[date, DayEnergy]:
    """The energies of the days of a time; runs in the executor of the recorder."""
    days: dict[date, list[Hour]] = {}
    for hour in read_hours(hass, ask):
        days.setdefault(_local_day(hour.start, zone), []).append(hour)
    return {day: _day_energy(hours) for day, hours in days.items()}


def _read_compared(
    hass: HomeAssistant, ask: Question, held: Held
) -> Compared | None:
    """A day beside its suggestion; runs in the executor of the recorder.

    ``ask`` begins one hour before the day, for the charge at its start.
    """
    first = ask.start + _HOUR
    hours = read_hours(hass, ask)
    if not hours or hours[0].start != ask.start:
        return None
    day = [hour for hour in hours if hour.start >= first]
    charges = [
        None if "percent" in hour.lacking else hour.percent
        for hour in (hours[0], hours[-1])
    ]
    return compare(
        held,
        [
            Measured(
                start=hour.start,
                sun=hour.flow.sun,
                house=hour.flow.house,
                imported=hour.flow.imported,
                exported=hour.flow.exported,
                buy=hour.buy,
                sell=hour.sell,
                whole=not (hour.lacking - {"percent"}),
            )
            for hour in day
        ],
        *charges,
    )


# --- The answer, calculated away from the loop --------------------------------


def _round(value: float | None, digits: int = 0) -> float | None:
    if value is None:
        return None
    return round(value, digits) if digits else round(value)


def _flow(value: Flow) -> dict[str, float | None]:
    return {f.name: _round(getattr(value, f.name)) for f in fields(Flow)}


def _today(hours: Sequence[Hour] | None) -> dict[str, Any] | None:
    if hours is None:
        return None
    sums = _sums(hours)
    return {
        "hours": [
            {
                "start": hour.start.isoformat(),
                **_flow(hour.flow),
                "percent": _round(hour.percent, 1),
                "buy": _round(hour.buy, 5),
                "sell": _round(hour.sell, 5),
            }
            for hour in hours
        ],
        "sums": {k: _round(v, 2 if k in _MONEY else 0) for k, v in sums.items()},
    }


def _battery(of: _Snapshot) -> Battery | None:
    """The battery as it is, None while something of it is not known."""
    charging, discharging = (
        max((p for day in of.past.values() if (p := getattr(day, way))), default=None)
        for way in ("charging", "discharging")
    )
    # In a dark month it may never have been charged; most can do both alike.
    charging, discharging = charging or discharging, discharging or charging
    if (
        of.capacity is None
        or of.percent is None
        or of.reserve is None
        or charging is None
        or discharging is None
    ):
        return None
    return Battery(
        capacity=of.capacity,
        charge=of.capacity * of.percent / 100,
        reserve=of.capacity * of.reserve / 100,
        charging=charging,
        discharging=discharging,
    )


def _whole_hours(start: datetime, end: datetime) -> list[datetime]:
    """The hours of UTC that begin in a time, as the statistics count them."""
    first = start.replace(minute=0, second=0, microsecond=0)
    if first < start:
        first += _HOUR
    hours = []
    while first < end:
        hours.append(first)
        first += _HOUR
    return hours


def _sun_of(quarters: Mapping[datetime, float], start: datetime) -> float | None:
    """The forecast of an hour in Wh, None where it has a gap."""
    watts = [quarters.get(start + n * _QUARTER) for n in range(4)]
    known = [w for w in watts if w is not None]
    return sum(known) / 4 if len(known) == 4 else None


@dataclass(frozen=True, slots=True)
class _Ahead:
    """The hours from midnight to the end of tomorrow, and those still to come."""

    usual: dict[date, Usual]
    hours: list[datetime]
    sun: dict[datetime, float | None]
    house: dict[datetime, float | None]
    coming: list[Coming]


def _ahead(of: _Snapshot) -> _Ahead | None:
    if of.sensors.house_known is None:
        return None
    midnight, next_midnight, end = of.midnights
    today = _local_day(midnight, of.zone)
    houses = {day: past.house for day, past in of.past.items()}
    days: dict[date, Usual] = {
        day: usual(houses, day, today) for day in (today, today + timedelta(days=1))
    }
    hours = _whole_hours(midnight, end)
    sun = {at: _sun_of(of.sun, at) for at in hours}
    house: dict[datetime, float | None] = {}
    for at in hours:
        local = at.astimezone(of.zone)
        house[at] = days[local.date()].hours.get(local.hour)

    coming = []
    for at in hours:
        if at + _HOUR <= of.now:
            continue
        begins = max(at, of.now)
        rest = (at + _HOUR - begins) / _HOUR
        s, h = sun[at], house[at]
        coming.append(
            Coming(
                start=begins,
                end=at + _HOUR,
                sun=None if s is None else s * rest,
                house=None if h is None else h * rest,
            )
        )
    return _Ahead(days, hours, sun, house, coming)


def _expected(of: _Snapshot, known: _Ahead | None) -> dict[str, Any] | None:
    if known is None:
        return None
    midnight, next_midnight, end = of.midnights
    days, hours, sun, house, coming = (
        known.usual,
        known.hours,
        known.sun,
        known.house,
        known.coming,
    )
    battery = _battery(of) if of.sensors.has_battery else None
    unknown = of.sensors.has_battery and battery is None
    ahead = outlook(battery, [] if unknown else coming)
    steps = {
        step.start.replace(minute=0, second=0, microsecond=0): step
        for step in ahead.hours
    }

    def left(first: datetime, last: datetime) -> float | None:
        """What goes to the grid, None unless all of the time is known."""
        asked = [at for at in hours if at + _HOUR > of.now and first <= at < last]
        if not asked or any(at not in steps for at in asked):
            return None
        return _round(sum(steps[at].exported for at in asked))

    def charge(at: datetime) -> float | None:
        if battery is None or at not in steps or steps[at].charge is None:
            return None
        return _round(steps[at].charge / battery.capacity * 100, 1)

    return {
        "hours": [
            {
                "start": at.isoformat(),
                "sun": _round(sun[at]),
                "house": _round(house[at]),
                "percent": charge(at),
                "imported": _round(steps[at].imported) if at in steps else None,
                "exported": _round(steps[at].exported) if at in steps else None,
            }
            for at in hours
        ],
        "usual": {
            name: {"weekdays": value.weekdays, "recent": value.recent}
            for name, value in zip(("today", "tomorrow"), days.values(), strict=True)
        },
        "full_at": ahead.full_at.isoformat() if ahead.full_at else None,
        "empty_at": ahead.empty_at.isoformat() if ahead.empty_at else None,
        "until": (max(steps) + _HOUR).isoformat() if steps else None,
        "left_over": {
            "today": left(midnight, next_midnight),
            "tomorrow": left(next_midnight, end),
        },
    }


def _known(
    now: datetime,
    end: datetime,
    buy: tuple[Setting, Mapping[datetime, float]],
    sell: tuple[Setting, Mapping[datetime, float]],
) -> list[dict[str, Any]]:
    """The hours after the running one that a price sensor names."""
    hours = sorted(at for at in {*buy[1], *sell[1]} if now < at < end)
    return [
        {
            "start": at.isoformat(),
            **{
                name: _round(
                    known.get(at) if setting.entity else setting.fixed, 5
                )
                for name, (setting, known) in (("buy", buy), ("sell", sell))
            },
        }
        for at in hours
    ]


def _period(of: _Snapshot, today: dict[str, Any] | None) -> dict[str, Any]:
    names = _VALUES
    days: list[dict[str, Any]] = []
    for day in of.days:
        if not of.start.isoformat() <= day <= of.end.isoformat():
            continue
        kept = of.days.day(day)
        values = {name: getattr(kept, name) for name in names}
        for name in _MONEY:
            values[name] = None if values[name] is None else values[name] / 100
        mark = {"rough": True} if kept.rough else {}
        days.append({"day": day, **values, **mark})
    running = _local_day(of.now, of.zone)
    if today is not None and of.start <= running <= of.end:
        so_far = {name: today["sums"][name] for name in names}
        if any(value is not None for value in so_far.values()):
            days.append({"day": running.isoformat(), **so_far})
    sums: dict[str, float | None] = {}
    for name in names:
        known = [day[name] for day in days if day[name] is not None]
        sums[name] = _round(sum(known), 2 if name in _MONEY else 0) if known else None
    return {"first": next(iter(of.days), None), "days": days, "sums": sums}


def _suggested(of: _Snapshot, rests_on: str) -> Held | None:
    """The suggestion of today as it is to be held, None while there is none."""
    assert of.wanted is not None
    ahead = _ahead(of)
    found = priced(
        of.wanted,
        _battery(of),
        None if ahead is None else ahead.coming,
        []
        if ahead is None
        else [u.weekdays + u.recent for u in ahead.usual.values()],
        of.now,
        of.zone,
    )
    if isinstance(found, str):
        return None
    battery, hours, _ = found
    midnight, next_midnight, _ = of.midnights
    today = _whole_hours(midnight, next_midnight)
    # Not when the first hour of the day is over already.
    begins = hours[0].coming.start.replace(minute=0, second=0, microsecond=0)
    if begins != today[0] or len(hours) < len(today):
        return None
    said = suggest(battery, hours)
    plan = said.plan if said else ((SELF, 0.0),) * len(hours)
    return Held(
        rests_on,
        battery.capacity,
        battery.reserve,
        battery.charging,
        battery.discharging,
        tuple(plan[: len(today)]),
    )


def _compared(of: _Snapshot) -> list[dict[str, Any]]:
    assert of.compared is not None
    found: list[dict[str, Any]] = []
    for day in of.compared:
        if not of.start.isoformat() <= day <= of.end.isoformat():
            continue
        if (value := of.compared.day(day)) is None:
            found.append({"day": day, "gain": None})
            continue
        ways = {
            name: {k: _round(v, 2 if k == "worth" else 0) for k, v in way.items()}
            for name, way in asdict(value).items()
        }
        found.append({"day": day, "gain": value.gain, **ways})
    return found


def _answer(of: _Snapshot) -> dict[str, Any]:
    """Everything that takes a while; no Home Assistant in here."""
    today = _today(of.today)
    ahead = _ahead(of)
    answer = {
        "today": today,
        "expected": _expected(of, ahead),
        "period": _period(of, today),
    }
    if of.wanted is not None:
        answer["suggestion"] = advice(
            of.wanted,
            _battery(of),
            None if ahead is None else ahead.coming,
            []
            if ahead is None
            else [u.weekdays + u.recent for u in ahead.usual.values()],
            of.now,
            of.zone,
            of.memo,
        )
    if of.compared is not None:
        answer["compared"] = _compared(of)
    return answer


def _paid_off(
    cost: float,
    since: date | None,
    today: date,
    days: EnergyDays,
    history: Mapping[str, Any],
) -> PaidOff:
    """How far the plant is, by everything that is kept."""
    brought = {
        date.fromisoformat(day): value / 100
        for day in days
        if (value := days.day(day).brought) is not None
    }
    measured, _ = History.from_dict(history)
    sun = {
        date.fromisoformat(day): float(value)
        for day in history["days"]
        if (value := measured.day(day).measured) is not None
    }
    return paid_off(cost, since, today, brought, sun)


class HouseEnergy:
    """Reads and remembers what the command needs of one plant."""

    def __init__(self, hass: HomeAssistant, entry: IntegrationConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        given = entry.options.get(CONF_ENERGY, {})
        self.sensors = Sensors.of(given)
        self._memo = Memo()
        self.suggests = given.get(CONF_BATTERY_MODE) == BATTERY_SUGGESTS
        # Prices of the days before, read once a day.
        self._daily: tuple[date, dict[str, dict[int, float]]] | None = None
        self.plant_cost: float | None = given.get(CONF_PLANT_COST)
        since = given.get(CONF_PLANT_SINCE)
        self.plant_since = date.fromisoformat(since) if since else None
        self._past: dict[date, PastDay] = {}
        # The hours of today with the five minutes they were read in.
        self._today: tuple[tuple[date, int], list[Hour]] | None = None
        self._asking = asyncio.Lock()
        self._paid: tuple[tuple[Any, ...], PaidOff] | None = None
        self._warned = False
        self._holding = asyncio.Lock()

    @callback
    def async_start(self) -> None:
        """Hold the suggestion of every day, shortly after midnight."""
        self._entry.async_on_unload(
            async_track_time_change(
                self._hass,
                self.async_hold_suggestion,
                minute=range(0, 60, 5),
                second=0,
            )
        )
        self._entry.async_on_unload(
            async_at_started(self._hass, self.async_hold_suggestion)
        )

    def _rests_on(self) -> str:
        """The settings a suggestion was made with, as a short string."""
        options = self._entry.options.get(CONF_ENERGY, {})
        given = [
            _RULES,
            {k: v for k, v in sorted(options.items()) if k not in _BESIDE},
            sorted(_sensors(self._entry).values()),
        ]
        return hashlib.sha256(json.dumps(given).encode()).hexdigest()[:16]

    async def async_hold_suggestion(self, _now: Any = None) -> None:
        """Hold the suggestion of today, while it is early enough (ADR-0016).

        Called every five minutes and after a start; only the first hour of a day
        does something. A day without a suggestion by then is not compared.
        """
        history = self._entry.runtime_data.history
        if not (self.suggests and self.sensors.has_battery and history.available):
            return
        async with self._holding:
            now = dt_util.utcnow()
            today = dt_util.as_local(now).date()
            since = now - dt_util.start_of_local_day(today).astimezone(UTC)
            held = history.compared.held(today.isoformat())
            if since < _HOLD_FROM or held is not None:
                return
            if since >= _HOLD_UNTIL:
                # A start in the middle of the very first day counts for nothing.
                if history.compared:
                    await history.async_hold(today, None)
                return
            await history.async_hold(today, None)
            try:
                snapshot = await self._async_snapshot(now, None, today, today)
                held = await self._hass.async_add_executor_job(
                    _suggested, snapshot, self._rests_on()
                )
            except Exception as err:
                self._log_failure(err)
                return
            if held is not None:
                await history.async_hold(today, held)

    async def _async_compare(self, last: date) -> None:
        """Compare the held days that are over with what happened on them."""
        history = self._entry.runtime_data.history
        rests_on = self._rests_on()
        for name in history.compared.waiting():
            if (day := date.fromisoformat(name)) > last:
                continue
            held = history.compared.held(name)
            found = None
            # Older days have no statistics of five minutes that could be trusted.
            recent = day > last - timedelta(days=RECENT_DAYS)
            if held is not None and held.rests_on == rests_on and recent:
                hours = _whole_hours(
                    dt_util.start_of_local_day(day).astimezone(UTC),
                    dt_util.start_of_local_day(day + timedelta(days=1)).astimezone(UTC),
                )
                found = await history.async_query(
                    _read_compared,
                    self._question(hours[0] - _HOUR, hours[-1] + _HOUR),
                    held,
                )
            history.async_compared(day, found)

    def _question(self, start: datetime, end: datetime, **more: bool) -> Question:
        config = self._hass.config
        return Question(
            start=start,
            end=end,
            sensors=self.sensors,
            panels=frozenset(_sensors(self._entry).values()),
            latitude=config.latitude,
            longitude=config.longitude,
            **more,
        )

    def _log_failure(self, err: Exception) -> None:
        """Say once that reading fails, without what a foreign error may carry."""
        log = _LOGGER.debug if self._warned else _LOGGER.warning
        self._warned = True
        log("Statistics of house, grid and battery not read: %s", type(err).__name__)

    async def async_read_recent(self) -> None:
        """Read what is missing of the days that are over, every night.

        First the energies to keep, then the consumption by the hour, which stays
        in memory: it is read again in a few seconds, and nobody has to find it
        in a file.
        """
        if not self.sensors.any:
            return
        try:
            last = _last_readable(dt_util.utcnow())
            await self._async_keep(
                [last - timedelta(days=n) for n in range(RECENT_DAYS)]
            )
            await self._async_learn(
                [last - timedelta(days=n) for n in range(PAST_DAYS)]
            )
            await self._async_compare(last)
            self._warned = False
        except Exception as err:
            self._log_failure(err)

    async def _async_keep(self, days: Sequence[date]) -> None:
        history = self._entry.runtime_data.history
        # With other sensors, the other direction or other rules they are read anew.
        rests_on = [_RULES, *self.sensors.signature]
        anew = history.energy_rests_on != rests_on
        asked = [day for day in days if anew or day.isoformat() not in history.energies]
        for first, last in _spans(asked):
            read = await history.async_query(
                _read_days, *self._of_days(first, last, prices=True)
            )
            for day, value in read.items():
                history.async_keep_energy(day, value)
        history.async_energy_rests_on(rests_on)

    async def async_read_past(self, days: Sequence[date]) -> bool:
        """Keep older days for a fetch of the past; whether that brought any.

        Without prices: nobody knows what they were then (ADR-0015). A day that
        is there stays as it is.
        """
        history = self._entry.runtime_data.history
        changed = False
        for first, last in _spans(days):
            read = await history.async_query(
                _read_days, *self._of_days(first, last, prices=False)
            )
            for day, value in read.items():
                if day.isoformat() not in history.energies:
                    # A day without feeding in earned 0 at any price. Beside what
                    # is not known that would pass for all it brought.
                    value = replace(value, cost=None, earned=None, saved=None)
                    changed |= history.async_keep_energy(day, value)
        return changed

    async def _async_learn(self, days: Sequence[date]) -> None:
        history = self._entry.runtime_data.history
        self._past = {day: past for day, past in self._past.items() if day in days}
        for first, last in _spans([day for day in days if day not in self._past]):
            read = await history.async_query(
                _read_past, *self._of_days(first, last, fine=False, prices=False)
            )
            self._past |= {
                day: read.get(day, PastDay({}, None, None))
                for n in range((last - first).days + 1)
                for day in (first + timedelta(days=n),)
            }

    def _of_days(
        self, first: date, last: date, **more: bool
    ) -> tuple[Question, tzinfo]:
        return (
            self._question(
                dt_util.start_of_local_day(first).astimezone(UTC),
                dt_util.start_of_local_day(last + timedelta(days=1)).astimezone(UTC),
                **more,
            ),
            dt_util.get_default_time_zone(),
        )

    async def _async_today(self) -> list[Hour] | None:
        """The hours of today, read at most once in five minutes."""
        if not self.sensors.any or not self._entry.runtime_data.history.available:
            return None
        async with self._asking:
            now = dt_util.utcnow()
            today = dt_util.as_local(now).date()
            key = today, int((now.timestamp() - _FINE_READY) // _FINE)
            if self._today is not None and self._today[0] == key:
                return self._today[1]
            start = dt_util.start_of_local_day(today).astimezone(UTC)
            try:
                hours = await get_instance(self._hass).async_add_executor_job(
                    read_hours, self._hass, self._question(start, now)
                )
            except Exception as err:
                self._log_failure(err)
                return None
            self._today = key, hours
            return hours

    async def _async_daily_prices(self, today: date) -> dict[str, dict[int, float]]:
        """The usual price of every hour, of the prices that come from a sensor."""
        if self._daily is not None and self._daily[0] == today:
            return self._daily[1]
        asked = {
            name: setting
            for name, setting in (
                ("buy", self.sensors.buy),
                ("sell", self.sensors.sell),
            )
            if setting.entity
        }
        if not asked or not self._entry.runtime_data.history.available:
            return {}
        start, end = (
            dt_util.start_of_local_day(day).astimezone(UTC)
            for day in (today - timedelta(days=PRICE_DAYS), today)
        )
        zone = dt_util.get_default_time_zone()

        def read() -> dict[str, dict[int, float]]:
            return {
                name: daily_prices(
                    price_history(self._hass, setting, start, end), start, end, zone
                )
                for name, setting in asked.items()
            }

        try:
            daily = await get_instance(self._hass).async_add_executor_job(read)
        except Exception as err:
            self._log_failure(err)
            return {}
        self._daily = today, daily
        return daily

    def _sun_expected(self) -> dict[datetime, float]:
        """The forecast of the plant by quarters of an hour, in W."""
        data = self._entry.runtime_data.coordinator.data
        if data is None or (expected := data.forecast_energy) is None:
            return {}
        return {
            at: sum(surfaces.values())
            for curve in (expected.today_curve, expected.tomorrow_curve)
            for at, surfaces in curve.items()
        }

    async def _async_paid_off(self, today: date) -> dict[str, Any] | None:
        if self.plant_cost is None:
            return None
        history = self._entry.runtime_data.history
        key = today, len(history.energies), len(history.days)
        if self._paid is None or self._paid[0] != key:
            result = await self._hass.async_add_executor_job(
                _paid_off,
                self.plant_cost,
                self.plant_since,
                today,
                history.energies.copy(),
                history.days.as_dict(),
            )
            self._paid = key, result
        value = asdict(self._paid[1])
        return {
            "cost": self.plant_cost,
            **value,
            "brought": _round(value["brought"], 2),
            "estimated": _round(value["estimated"], 2),
            "share": _round(value["share"], 4),
            "about": value["about"].isoformat() if value["about"] else None,
        }

    def _set(self) -> dict[str, Any]:
        sensors = self.sensors
        mode = {"battery_mode": BATTERY_SUGGESTS} if self.suggests else {}
        return {
            **mode,
            "house": sensors.house_known,
            "grid": bool(sensors.grid.entities),
            "battery": bool(sensors.battery.entities),
            "percent": sensors.percent is not None,
            "capacity": sensors.capacity.kind is not None,
            "reserve": sensors.reserve.kind is not None,
            "buy": sensors.buy.kind,
            "sell": sensors.sell.kind,
            "plant_cost": self.plant_cost is not None,
            "plant_since": self.plant_since.isoformat() if self.plant_since else None,
        }

    async def _async_statistics(self) -> dict[str, Any]:
        """Whether there is a past, and which parts have none."""
        history = self._entry.runtime_data.history
        parts = self.sensors.parts
        ids = {entity for entities in parts.values() for entity in entities}
        without = await history.async_without_statistics(ids)
        return {
            "available": history.available,
            "missing": [p for p, given in parts.items() if without.intersection(given)],
        }

    async def _async_snapshot(
        self, now: datetime, hours: list[Hour] | None, start: date, end: date
    ) -> _Snapshot:
        """What the hours ahead and a period are calculated from."""
        hass, sensors = self._hass, self.sensors
        data = self._entry.runtime_data
        today = dt_util.as_local(now).date()
        midnights = tuple(
            dt_util.start_of_local_day(today + timedelta(days=n)).astimezone(UTC)
            for n in range(3)
        )
        wanted = None
        if self.suggests and sensors.has_battery:
            daily = await self._async_daily_prices(today)
            buy_known, sell_known = (
                coming_prices(hass, setting, now)
                for setting in (sensors.buy, sensors.sell)
            )
            wanted = Wanted(
                buy=sensors.buy,
                sell=sensors.sell,
                buy_now=price(hass, sensors.buy),
                sell_now=price(hass, sensors.sell),
                buy_daily=daily.get("buy", {}),
                sell_daily=daily.get("sell", {}),
                late="percent" in late(hass, sensors),
                buy_known=buy_known,
                sell_known=sell_known,
            )
        return _Snapshot(
            now=now,
            zone=dt_util.get_default_time_zone(),
            midnights=midnights,
            sensors=sensors,
            today=hours,
            past=dict(self._past),
            sun=self._sun_expected(),
            percent=percent(hass, sensors.percent),
            capacity=capacity(hass, sensors.capacity),
            reserve=reserve(hass, sensors.reserve),
            days=data.history.energies.copy(),
            start=start,
            end=end,
            wanted=wanted,
            memo=self._memo,
            compared=None if wanted is None else data.history.compared.copy(),
        )

    async def async_answer(self, start: date, end: date) -> dict[str, Any]:
        """What ``bright_side/energy`` answers, for a period."""
        hass, sensors = self._hass, self.sensors
        hours = await self._async_today()
        statistics = await self._async_statistics()

        sun = self._entry.runtime_data.coordinator.power_now()
        now = dt_util.utcnow()
        today = dt_util.as_local(now).date()
        snapshot = await self._async_snapshot(now, hours, start, end)
        flowing = flow_now(hass, sensors, sun)
        charge, usable = snapshot.percent, snapshot.capacity
        lowest = snapshot.reserve
        buy, sell = price(hass, sensors.buy), price(hass, sensors.sell)
        asked = {
            "sun": (sensors.any, sun),
            "house": (sensors.house, flowing.house),
            "grid": (sensors.grid.entities, flowing.imported),
            "battery": (sensors.battery.entities, flowing.charged),
            "percent": (sensors.percent, charge),
            "capacity": (sensors.capacity.kind, usable),
            "reserve": (sensors.reserve.kind, lowest),
            "buy": (sensors.buy.kind, buy),
            "sell": (sensors.sell.kind, sell),
        }
        behind = late(hass, sensors)
        buy_known, sell_known = (
            coming_prices(hass, setting, now)
            for setting in (sensors.buy, sensors.sell)
        )
        midnights = snapshot.midnights
        answer = await hass.async_add_executor_job(_answer, snapshot)
        return {
            "set": self._set(),
            "missing": [
                part for part, (is_set, v) in asked.items() if is_set and v is None
            ],
            "late": behind,
            "statistics": statistics,
            "currency": hass.config.currency,
            "now": {
                **_flow(flowing),
                "percent": _round(charge, 1),
                "capacity": _round(usable),
                "reserve": _round(lowest, 1) if sensors.reserve.kind else None,
                "buy": _round(buy, 5),
                "sell": _round(sell, 5),
            },
            "known": _known(
                now,
                midnights[2],
                (sensors.buy, buy_known),
                (sensors.sell, sell_known),
            ),
            **answer,
            "paid_off": await self._async_paid_off(today),
        }


@callback
def async_register(hass: HomeAssistant) -> None:
    """Answer the command, once per Home Assistant run."""
    websocket_api.async_register_command(hass, _ws_energy)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/energy",
        vol.Optional("entry_id"): cv.string,
        vol.Optional("start"): cv.date,
        vol.Optional("end"): cv.date,
    }
)
@websocket_api.async_response
async def _ws_energy(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """House, grid, battery and money; the form is at the top of this module."""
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
    connection.send_result(
        msg["id"], await entry.runtime_data.energy.async_answer(start, end)
    )
