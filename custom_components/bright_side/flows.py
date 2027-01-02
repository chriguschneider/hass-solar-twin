"""Reads what house, grid and battery do, now and in the past (ADR-0015).

Every sensor is optional. Here they get one meaning: power in W, never negative,
with the direction in the name. The past comes from the statistics of Home
Assistant, those of five minutes where there still are any: an hour in which a
sensor for both ways went up and down has a mean that hides both.

Nothing here keeps, logs or judges a value.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .const import (
    BATTERY_CHARGES,
    CONF_BATTERY_CAPACITY,
    CONF_BATTERY_CAPACITY_ENTITY,
    CONF_BATTERY_CHARGING,
    CONF_BATTERY_DISCHARGING,
    CONF_BATTERY_PERCENT,
    CONF_BATTERY_POSITIVE,
    CONF_BATTERY_POWER,
    CONF_BATTERY_RESERVE,
    CONF_BATTERY_RESERVE_ENTITY,
    CONF_BUY_PRICE,
    CONF_BUY_PRICE_ENTITY,
    CONF_GRID_EXPORT,
    CONF_GRID_IMPORT,
    CONF_GRID_POSITIVE,
    CONF_GRID_POWER,
    CONF_HOUSE_POWER,
    CONF_SELL_PRICE,
    CONF_SELL_PRICE_ENTITY,
    GRID_SELLS,
)
from .engine.balance import Flow, Slots, flow
from .engine.money import Money, money
from .engine.plant import BLACKOUT_ELEVATION
from .engine.sun import sun_position
from .engine.tariff import known_prices
from .readings import number, number_of, watts

if TYPE_CHECKING:
    from homeassistant.components.recorder.statistics import StatisticsRow

_HOUR = timedelta(hours=1)
_SLOTS = 12
# Inverters report every few seconds to minutes. A choice, not measured.
LATE = timedelta(minutes=15)

# Written in front of the slash of a price per kWh, a hundredth of the currency.
_HUNDREDTHS = frozenset(
    ("ct", "cent", "cents", "c", "¢", "rp", "rp.", "rappen", "p", "pence", "öre", "øre")
)
_PER_KWH = {"wh": 1000.0, "kwh": 1.0, "mwh": 0.001}


@dataclass(frozen=True, slots=True)
class TwoWay:
    """What comes into the house and what leaves it: one sensor, or one for each."""

    one: str | None = None
    # Whether a positive value of that one means leaving.
    reverse: bool = False
    into: str | None = None
    out: str | None = None

    @property
    def entities(self) -> tuple[str, ...]:
        """The sensors it is read from, empty while it is not set up."""
        if self.one:
            return (self.one,)
        return (self.into, self.out) if self.into and self.out else ()

    def read(self, value: Callable[[str], float | None]) -> tuple[float, float] | None:
        """Into the house and out of it, None unless both are known."""
        if self.one:
            if (both := value(self.one)) is None:
                return None
            both = -both if self.reverse else both
            return max(both, 0.0), max(-both, 0.0)
        if not self.into or not self.out:
            return None
        into, out = value(self.into), value(self.out)
        if into is None or out is None:
            return None
        # Some report what leaves as a negative number; the sensor says it all.
        return abs(into), abs(out)


@dataclass(frozen=True, slots=True)
class Setting:
    """A fixed number or a sensor."""

    fixed: float | None = None
    entity: str | None = None

    @property
    def kind(self) -> Literal["number", "sensor"] | None:
        """How it is set, None while it is not."""
        if self.entity:
            return "sensor"
        return None if self.fixed is None else "number"


@dataclass(frozen=True, slots=True)
class Sensors:
    """What is set up of house, grid, battery and prices."""

    house: str | None
    grid: TwoWay
    battery: TwoWay
    percent: str | None
    # kWh, percent and currency per kWh.
    capacity: Setting
    reserve: Setting
    buy: Setting
    sell: Setting

    @classmethod
    def of(cls, given: Mapping[str, Any]) -> Sensors:
        """Read the option."""
        get = given.get
        return cls(
            house=get(CONF_HOUSE_POWER),
            grid=TwoWay(
                one=get(CONF_GRID_POWER),
                reverse=get(CONF_GRID_POSITIVE) == GRID_SELLS,
                into=get(CONF_GRID_IMPORT),
                out=get(CONF_GRID_EXPORT),
            ),
            battery=TwoWay(
                one=get(CONF_BATTERY_POWER),
                reverse=get(CONF_BATTERY_POSITIVE) == BATTERY_CHARGES,
                into=get(CONF_BATTERY_DISCHARGING),
                out=get(CONF_BATTERY_CHARGING),
            ),
            percent=get(CONF_BATTERY_PERCENT),
            capacity=Setting(
                get(CONF_BATTERY_CAPACITY), get(CONF_BATTERY_CAPACITY_ENTITY)
            ),
            reserve=Setting(
                get(CONF_BATTERY_RESERVE), get(CONF_BATTERY_RESERVE_ENTITY)
            ),
            buy=Setting(get(CONF_BUY_PRICE), get(CONF_BUY_PRICE_ENTITY)),
            sell=Setting(get(CONF_SELL_PRICE), get(CONF_SELL_PRICE_ENTITY)),
        )

    @property
    def parts(self) -> dict[str, tuple[str, ...]]:
        """The sensors with a past of every part that is set up."""
        parts = {
            "house": (self.house,) if self.house else (),
            "grid": self.grid.entities,
            "battery": self.battery.entities,
            "percent": (self.percent,) if self.percent else (),
        }
        return {part: entities for part, entities in parts.items() if entities}

    @property
    def has_battery(self) -> bool:
        """Whether there is a battery, also one that says only how full it is."""
        return bool(self.battery.entities or self.percent)

    @property
    def house_known(self) -> Literal["sensor", "calculated"] | None:
        """How the consumption is known. Without a sensor it takes all the others."""
        if self.house:
            return "sensor"
        if not self.grid.entities or (self.has_battery and not self.battery.entities):
            return None
        return "calculated"

    @property
    def any(self) -> bool:
        """Whether anything flows that can be measured."""
        return bool(self.parts)

    @property
    def signature(self) -> list[Any]:
        """What the days rest on. Prices do not count: old days keep theirs."""
        return [
            self.house,
            *([self.grid.reverse] if self.grid.one else []),
            *self.grid.entities,
            None,
            *([self.battery.reverse] if self.battery.one else []),
            *self.battery.entities,
            self.has_battery,
        ]


# --- Right now ----------------------------------------------------------------


def _price_of(given: tuple[float, str | None] | None) -> float | None:
    """A price in the currency per kWh, whatever its sensor counts in."""
    if given is None:
        return None
    value, unit = given
    money_, _, energy = (unit or "").strip().lower().partition("/")
    if money_.strip() in _HUNDREDTHS:
        value /= 100
    return value * _PER_KWH.get(energy.strip(), 1.0)


def price(hass: HomeAssistant, setting: Setting) -> float | None:
    """A price right now."""
    if setting.entity:
        return _price_of(number(hass, setting.entity))
    return setting.fixed


# The least a state may differ from the list of its own sensor, per kWh: a
# twentieth of a hundredth of the currency.
_ROUNDING = 0.0005


def coming_prices(
    hass: HomeAssistant, setting: Setting, now: datetime
) -> dict[datetime, float]:
    """The prices a price sensor names from this hour on, by the hour in UTC.

    From its attributes, converted like its state. Empty for a fixed number and
    where no list agrees with the state.
    """
    if not setting.entity:
        return {}
    state = hass.states.get(setting.entity)
    if state is None or (given := number_of(state)) is None:
        return {}
    unit = given[1]
    one = _price_of((1.0, unit))
    assert one is not None
    found = known_prices(
        state.attributes,
        state.state,
        now,
        dt_util.get_default_time_zone(),
        _ROUNDING / one,
    )
    return {hour: one * value for hour, value in found.items()}


def capacity(hass: HomeAssistant, setting: Setting) -> float | None:
    """The usable capacity in Wh; a sensor without a unit is taken for kWh."""
    unit: str | None = None
    value = setting.fixed
    if setting.entity:
        if (given := number(hass, setting.entity)) is None:
            return None
        value, unit = given
    if value is None or value <= 0:
        return None
    if unit is None:
        unit = UnitOfEnergy.KILO_WATT_HOUR
    if unit not in EnergyConverter.VALID_UNITS:
        return None
    return EnergyConverter.convert(value, unit, UnitOfEnergy.WATT_HOUR)


def percent(hass: HomeAssistant, entity: str | None) -> float | None:
    """A share of the battery in percent, between 0 and 100."""
    if (given := number(hass, entity)) is None or given[1] not in (None, PERCENTAGE):
        return None
    return min(max(given[0], 0.0), 100.0)


def reserve(hass: HomeAssistant, setting: Setting) -> float | None:
    """The charge it does not go below. Nothing set means down to 0."""
    if setting.entity:
        return percent(hass, setting.entity)
    return 0.0 if setting.fixed is None else setting.fixed


def flow_now(hass: HomeAssistant, sensors: Sensors, sun: float | None) -> Flow:
    """What flows at this moment in W."""

    def slots(way: TwoWay, there: bool) -> Slots | None:
        if not there:
            return None
        pair = way.read(lambda entity: watts(hass, entity))
        return {} if pair is None else {0: pair}

    return flow(
        sun,
        watts(hass, sensors.house),
        slots(sensors.grid, bool(sensors.grid.entities)),
        slots(sensors.battery, sensors.has_battery),
        bool(sensors.house),
    )


def late(hass: HomeAssistant, sensors: Sensors) -> list[str]:
    """The parts whose sensor has a value but has not reported for a while."""
    before = dt_util.utcnow() - LATE

    def waits(entity: str) -> bool:
        state = hass.states.get(entity)
        return number_of(state) is not None and state.last_reported < before

    return [part for part, ids in sensors.parts.items() if any(map(waits, ids))]


# --- The past -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hour:
    """One hour that has begun: energies in Wh, prices per kWh."""

    start: datetime
    flow: Flow
    # The charge at its end.
    percent: float | None
    buy: float | None
    sell: float | None
    money: Money
    # A sensor for both ways counted with the mean of the whole hour.
    rough: bool = False
    # Parts with a sensor that lacks some of the five minutes of the hour.
    lacking: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Question:
    """What to read, put together on the loop for the executor."""

    start: datetime
    end: datetime
    sensors: Sensors
    # The power sensor of every panel, or of a surface without panels.
    panels: frozenset[str]
    latitude: float
    longitude: float
    # Five-minute statistics as well. They are kept for some ten days.
    fine: bool = True
    prices: bool = True


type _Values = dict[str, dict[float, float]]


def _by_time(rows: Mapping[str, Sequence[StatisticsRow]]) -> _Values:
    return {
        entity: {
            row["start"]: mean for row in given if (mean := row.get("mean")) is not None
        }
        for entity, given in rows.items()
    }


def price_history(
    hass: HomeAssistant, setting: Setting, start: datetime, end: datetime
) -> Callable[[datetime, datetime], float | None]:
    """The mean price between two times.

    From the states: a price is often no measurement and has no statistics.
    """
    if not setting.entity:
        return lambda _start, _end: setting.fixed
    from homeassistant.components.recorder.history import state_changes_during_period

    found = state_changes_during_period(hass, start, end, setting.entity)
    states: list[State] = found.get(setting.entity.lower(), [])
    steps = [(state.last_updated, _price_of(number_of(state))) for state in states]

    def mean(start: datetime, end: datetime) -> float | None:
        seconds = weighted = 0.0
        for n, (since, value) in enumerate(steps):
            until = steps[n + 1][0] if n + 1 < len(steps) else end
            length = (min(until, end) - max(since, start)).total_seconds()
            if value is not None and length > 0:
                seconds += length
                weighted += value * length
        return weighted / seconds if seconds else None

    return mean


def read_hours(hass: HomeAssistant, ask: Question) -> list[Hour]:
    """Every hour that begins in a time; runs in the executor of the recorder.

    The one that is running ends with its last five minutes, so its energies are
    those until then.
    """
    # Here, so that nothing of the recorder is loaded where there is none.
    from homeassistant.components.recorder.statistics import statistics_during_period

    sensors = ask.sensors
    others = {entity for ids in sensors.parts.values() for entity in ids}
    now = dt_util.utcnow()

    def means(
        ids: set[str], start: datetime, period: Literal["5minute", "hour"]
    ) -> _Values:
        if not ids or start >= ask.end:
            return {}
        rows = statistics_during_period(
            hass, start, ask.end, ids, period, {"power": "W"}, {"mean"}
        )
        return _by_time(rows)

    hourly = means(others | ask.panels, ask.start, "hour")
    fine = means(others, ask.start, "5minute") if ask.fine else {}
    # The hour that has just ended has no mean yet, nor has the one that runs.
    last = now.replace(minute=0, second=0, microsecond=0)
    if ask.end > last:
        begins = max(ask.start, last - _HOUR)
        fine |= means(set(ask.panels), begins, "5minute")
    buy, sell = (
        price_history(hass, setting, ask.start, ask.end)
        if ask.prices else (lambda _start, _end: None)
        for setting in (sensors.buy, sensors.sell)
    )
    # Which five minutes of an hour there are, for every sensor.
    parts: dict[str, dict[float, list[float]]] = {}
    for entity, values in fine.items():
        for at in values:
            parts.setdefault(entity, {}).setdefault(at // 3600 * 3600, []).append(at)

    def at_times(entity: str, hour: float) -> dict[float, float]:
        """The means of five minutes, or the one of the hour."""
        if times := parts.get(entity, {}).get(hour):
            return {at: fine[entity][at] for at in times}
        mean = hourly.get(entity, {}).get(hour)
        return {} if mean is None else {hour: mean}

    def mean_of(entity: str, hour: float) -> float | None:
        if (mean := hourly.get(entity, {}).get(hour)) is not None:
            return mean
        values = at_times(entity, hour).values()
        return sum(values) / len(values) if values else None

    def slots(way: TwoWay, hour: float, there: bool) -> Slots | None:
        if not there:
            return None
        values = {entity: at_times(entity, hour) for entity in way.entities}
        times = sorted({at for given in values.values() for at in given})
        return {
            at: pair
            for at in times
            if (pair := way.read(lambda e, at=at: values[e].get(at))) is not None
        }

    def netted(way: TwoWay, hour: float) -> bool:
        """Whether a sensor for both ways has only the mean of this hour."""
        return (
            way.one is not None
            and hour not in parts.get(way.one, {})
            and hour in hourly.get(way.one, {})
        )

    def lacking(hour: float) -> frozenset[str]:
        return frozenset(
            part
            for part, ids in sensors.parts.items()
            if any(len(parts.get(e, {}).get(hour, ())) < _SLOTS for e in ids)
        )

    def sun_in(start: datetime, hour: float) -> float | None:
        known = [
            mean for entity in ask.panels if (mean := mean_of(entity, hour)) is not None
        ]
        if known:
            return max(sum(known), 0.0)
        if not ask.panels:
            return None
        middle = sun_position(start + _HOUR / 2, ask.latitude, ask.longitude)
        return 0.0 if middle.elevation <= BLACKOUT_ELEVATION else None

    hours: list[Hour] = []
    start = ask.start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    if start < ask.start:
        start += _HOUR
    while start < min(ask.end, now):
        hour, end = start.timestamp(), start + _HOUR
        length = 1.0
        if start == last:
            seen = {at for given in parts.values() for at in given.get(hour, ())}
            if not seen:
                break
            length = len(seen) / _SLOTS
            end = start + length * _HOUR
        values = flow(
            sun_in(start, hour),
            mean_of(sensors.house, hour) if sensors.house else None,
            slots(sensors.grid, hour, bool(sensors.grid.entities)),
            slots(sensors.battery, hour, sensors.has_battery),
            bool(sensors.house),
        ).scaled(length)
        charge = at_times(sensors.percent, hour) if sensors.percent else {}
        bought, sold = buy(start, end), sell(start, end)
        hours.append(
            Hour(
                start=start,
                flow=values,
                percent=charge[max(charge)] if charge else None,
                buy=bought,
                sell=sold,
                money=money(values, bought, sold),
                rough=netted(sensors.grid, hour) or netted(sensors.battery, hour),
                lacking=lacking(hour),
            )
        )
        start += _HOUR
    return hours
