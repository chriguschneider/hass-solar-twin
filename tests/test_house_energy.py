"""The command for house, grid, battery and money, and what fills it (ADR-0015).

A module of its own, like ``test_history_recorder.py``: the recorder must start
before ``hass``. The house is invented, and so is everything it uses.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import product
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import get_instance, statistics
from homeassistant.components.recorder.db_schema import Statistics, StatisticsShortTerm
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.bright_side.battery_advice import _price, _source
from custom_components.bright_side.const import DOMAIN
from custom_components.bright_side.coordinator import ForecastEnergy
from custom_components.bright_side.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.bright_side.engine.energy_days import DayEnergy
from custom_components.bright_side.engine.history import Day, History
from custom_components.bright_side.flows import Sensors, Setting, _price_of
from custom_components.bright_side.house_energy import HouseEnergy

from .conftest import PANELS, shine
from .synthetic import NOON

KEY = f"{DOMAIN}.greenwich.history"
HOUR, ONE_DAY = timedelta(hours=1), timedelta(days=1)
TODAY = date(2026, 6, 21)
YESTERDAY = TODAY - ONE_DAY
BACK, FRONT = "sensor.back_power", "sensor.wall_power"
METER, BATTERY, SOC = "sensor.meter", "sensor.battery", "sensor.soc"
HOUSE, TARIFF = "sensor.house", "sensor.tariff"
FLOWS = (
    "sun",
    "house",
    "imported",
    "exported",
    "charged",
    "discharged",
    "from_sun",
    "from_battery",
    "from_grid",
)
SIGNED = {
    "grid_power_entity": METER,
    "grid_positive": "buys",
    "battery_power_entity": BATTERY,
    "battery_positive": "charges",
    "battery_percent_entity": SOC,
    "battery_capacity": 10,
    "battery_reserve": 10,
    "buy_price": 0.3,
    "sell_price": 0.1,
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """Start the recorder, then load custom_components/ from this repo."""
    return


@pytest.fixture(autouse=True)
async def london(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> AsyncIterator[None]:
    """A summer day at the observatory (see ``test_history_recorder.py``)."""
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOON)
    yield
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)


type Course = float | Callable[[datetime], float | None]


def record(
    hass: HomeAssistant,
    sensor: str,
    start: datetime,
    end: datetime,
    course: Course,
    *,
    unit: str = "W",
    fine: bool = True,
    hourly: bool = True,
) -> None:
    """Statistics as Home Assistant makes them: of five minutes and of the hour."""
    short: dict[datetime, float] = {}
    at = start.astimezone(UTC)
    while at < end:
        value = course(dt_util.as_local(at)) if callable(course) else course
        if value is not None:
            short[at] = value
        at += timedelta(minutes=5)
    whole: dict[datetime, list[float]] = {}
    for at, value in short.items():
        whole.setdefault(at.replace(minute=0), []).append(value)
    last = dt_util.utcnow().replace(minute=0)
    long = {at: sum(v) / len(v) for at, v in whole.items() if at < last}
    for wanted, table, means in (
        (fine, StatisticsShortTerm, short),
        (hourly, Statistics, long),
    ):
        if wanted:
            get_instance(hass).async_import_statistics(
                {
                    "source": "recorder",
                    "statistic_id": sensor,
                    "name": None,
                    "unit_of_measurement": unit,
                    "unit_class": "power" if unit in ("W", "kW") else None,
                    "mean_type": StatisticMeanType.ARITHMETIC,
                    "has_sum": False,
                },
                [{"start": s, "mean": m, "min": m, "max": m} for s, m in means.items()],
                table,
            )


def midnight(day: date) -> datetime:
    return dt_util.start_of_local_day(day)


def by_day(watts: float) -> Callable[[datetime], float]:
    """From 9 to 17 of the clock."""
    return lambda at: watts if 9 <= at.hour < 17 else 0.0


def panels(hass: HomeAssistant, start: datetime, end: datetime) -> None:
    """3000 W from 9 to 17; the sensors are silent at night."""

    def course(at: datetime) -> float | None:
        return by_day(500)(at) if 5 <= at.hour < 22 else None

    for sensor in (*PANELS, BACK, FRONT):
        record(hass, sensor, start, end, course)


async def set_up(
    hass: HomeAssistant, entry: MockConfigEntry, energy: dict[str, Any] | None
) -> None:
    if energy is not None:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "energy": energy}
        )
    await async_wait_recording_done(hass)
    shine(hass, dt_util.utcnow(), 700, 90)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def ask(hass_ws_client: WebSocketGenerator, **more: Any) -> dict[str, Any]:
    client = await hass_ws_client()
    await client.send_json_auto_id({"type": "bright_side/energy", **more})
    response = await client.receive_json()
    assert response["success"], response
    return response["result"]


async def answer(entry: MockConfigEntry) -> dict[str, Any]:
    """The same without a connection: its token is not valid at another time."""
    today = dt_util.now().date()
    result = await entry.runtime_data.energy.async_answer(today, today)
    return json.loads(json.dumps(result))


def state(hass: HomeAssistant, sensor: str, value: Any, unit: str = "W") -> None:
    hass.states.async_set(sensor, str(value), {"unit_of_measurement": unit})


# --- Nothing, and every combination -------------------------------------------


async def test_nothing_is_set_up(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    await set_up(hass, config_entry, None)
    with patch.object(statistics, "statistics_during_period") as query:
        result = await ask(hass_ws_client)
        query.assert_not_called()
    assert not any(result["set"].values())
    assert result["missing"] == result["late"] == []
    assert result["today"] is result["expected"] is result["paid_off"] is None
    assert result["period"]["days"] == []
    assert result["now"]["house"] is None
    assert result["now"]["sun"] > 0


async def test_every_combination_answers(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """No error, and what is missing is said."""
    start = midnight(TODAY)
    await set_up(hass, config_entry, None)
    for sensor, watts in ((METER, 400), (BATTERY, -200), (HOUSE, 900)):
        record(hass, sensor, start, NOON, watts)
        state(hass, sensor, watts)
    state(hass, SOC, 50, "%")
    state(hass, TARIFF, 25, "ct/kWh")
    await async_wait_recording_done(hass)
    grids = (
        {},
        {"grid_power_entity": METER, "grid_positive": "buys"},
        {"grid_import_entity": METER, "grid_export_entity": "sensor.gone"},
    )
    batteries = (
        {},
        {"battery_power_entity": BATTERY, "battery_positive": "charges"},
        {"battery_charging_entity": METER, "battery_discharging_entity": BATTERY},
    )
    others = (
        ({}, {"house_power_entity": HOUSE}, {"house_power_entity": "sensor.gone"}),
        ({}, {"battery_percent_entity": SOC}),
        ({}, {"battery_capacity": 5}, {"battery_capacity_entity": "sensor.gone"}),
        ({}, {"buy_price_entity": TARIFF, "sell_price": 0}),
    )
    for chosen in product(grids, batteries, *others):
        options = {key: value for part in chosen for key, value in part.items()}
        entry = SimpleNamespace(
            options={"energy": options},
            subentries=config_entry.subentries,
            runtime_data=config_entry.runtime_data,
        )
        energy = HouseEnergy(hass, entry)
        result = await energy.async_answer(YESTERDAY, TODAY)
        json.dumps(result)
        grid, battery, house, percent, capacity, prices = chosen
        is_set, now = result["set"], result["now"]
        assert is_set["grid"] is bool(grid)
        assert is_set["battery"] is bool(battery)
        assert is_set["percent"] is bool(percent)
        assert ("grid" in result["missing"]) is (grid is grids[2])
        assert ("house" in result["missing"]) is (house == others[0][2])
        assert ("capacity" in result["missing"]) is (capacity == others[1 + 1][2])
        assert now["buy"] == (0.25 if prices else None)
        assert (now["imported"] is None) is (grid is not grids[1])
        assert (now["charged"] is None) is (not battery)
        if house == others[0][1]:
            assert now["house"] == 900
        elif not house:
            known = grid is grids[1] and (battery or not percent)
            assert (now["house"] is not None) is bool(known)
        if not any(chosen[:4]):
            assert result["today"] is None


# --- Right now ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("grid", "battery", "expected"),
    [
        # Both signs, W and kW, one sensor and two.
        (
            {METER: (-1.5, "kW")},
            {BATTERY: (500, "W")},
            (0, 1500, 500, 0),
        ),
        (
            {"sensor.buys": (0, "W"), "sensor.sells": (1.5, "kW")},
            {"sensor.in": (500, "W"), "sensor.out": (0, "W")},
            (0, 1500, 500, 0),
        ),
        # Some report what leaves as a negative number.
        (
            {"sensor.buys": (200, "W"), "sensor.sells": (-0.0, "kW")},
            {"sensor.in": (-500, "W"), "sensor.out": (0, "W")},
            (200, 0, 500, 0),
        ),
    ],
)
async def test_now(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    grid: dict,
    battery: dict,
    expected: tuple,
) -> None:
    options = {"battery_percent_entity": SOC, "battery_capacity_entity": "sensor.size"}
    if METER in grid:
        options |= {k: v for k, v in SIGNED.items() if "power" in k or "positive" in k}
    else:
        options |= {
            "grid_import_entity": "sensor.buys",
            "grid_export_entity": "sensor.sells",
            "battery_charging_entity": "sensor.in",
            "battery_discharging_entity": "sensor.out",
        }
    await set_up(hass, config_entry, options)
    for sensor, (value, unit) in (grid | battery).items():
        state(hass, sensor, value, unit)
    state(hass, SOC, 64, "%")
    state(hass, "sensor.size", 9000, "Wh")
    now = (await ask(hass_ws_client))["now"]
    assert (
        now["imported"],
        now["exported"],
        now["charged"],
        now["discharged"],
    ) == expected
    assert now["house"] == pytest.approx(
        now["sun"] + expected[0] - expected[1] - expected[2] + expected[3], abs=2
    )
    assert (now["percent"], now["capacity"], now["reserve"]) == (64, 9000, None)


async def test_the_other_sign_turns_it_round(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    turned = {"grid_positive": "sells", "battery_positive": "discharges"}
    await set_up(hass, config_entry, SIGNED | turned)
    state(hass, METER, 300)
    state(hass, BATTERY, 200)
    now = (await ask(hass_ws_client))["now"]
    assert (now["imported"], now["exported"]) == (0, 300)
    assert (now["charged"], now["discharged"]) == (0, 200)


async def test_sensors_that_say_nothing_or_come_late(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    await set_up(hass, config_entry, SIGNED)
    # Home Assistant has just started and the inverter is not there yet.
    result = await ask(hass_ws_client)
    assert result["missing"] == ["house", "grid", "battery", "percent"][1:]
    for value in ("unavailable", "unknown", "nan", "text"):
        state(hass, METER, value)
        state(hass, BATTERY, 0)
        result = await ask(hass_ws_client)
        assert result["now"]["house"] is None
        assert result["missing"] == ["grid", "percent"]
        assert result["late"] == []
    state(hass, METER, 100)
    state(hass, SOC, 140, "%")
    freezer.tick(timedelta(minutes=14))
    state(hass, BATTERY, 0)
    result = await ask(hass_ws_client)
    assert result["missing"] == result["late"] == []
    assert result["now"]["percent"] == 100
    freezer.tick(timedelta(minutes=2))
    result = await ask(hass_ws_client)
    # Still used, a sensor that only reports changes may be right.
    assert result["late"] == ["grid", "percent"]
    assert result["now"]["imported"] == 100


@pytest.mark.parametrize(
    ("value", "unit", "price"),
    [
        (0.25, "EUR/kWh", 0.25),
        (25, "ct/kWh", 0.25),
        (25, "Rp./kWh", 0.25),
        (250, "EUR/MWh", 0.25),
        (-0.02, None, -0.02),
    ],
)
def test_prices_in_every_unit(value: float, unit: str | None, price: float) -> None:
    assert _price_of((value, unit)) == pytest.approx(price)


# --- The days that are over ---------------------------------------------------


def both_ways(at: datetime) -> float:
    """Buys at night; by day it sells and buys within the same hour."""
    if not 9 <= at.hour < 17:
        return 400.0
    return -3000.0 if at.minute < 30 else 600.0


async def test_a_day_is_kept(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict,
) -> None:
    start, end = midnight(YESTERDAY), midnight(TODAY)
    panels(hass, start, end)
    record(hass, METER, start, end, both_ways)
    record(hass, BATTERY, start, end, by_day(0.5), unit="kW")
    await set_up(hass, config_entry, SIGNED)
    history = config_entry.runtime_data.history
    day = history.energies.day(YESTERDAY.isoformat())
    assert day == DayEnergy(
        # 16 h of 400 W, and 8 h of 3000 + 300 - 1500 - 500 W.
        house=16 * 400 + 8 * 1300,
        imported=16 * 400 + 8 * 300,
        exported=8 * 1500,
        charged=8 * 500,
        discharged=0,
        # While it buys by day the grid charges the battery: the sun carries the
        # house first. Only 100 W of it are left for the house.
        from_sun=8 * 1250,
        from_battery=0,
        from_grid=16 * 400 + 8 * 50,
        cost=264,
        earned=120,
        saved=240,
    )
    # The panels of the same day are where they always were.
    assert history.days.day(YESTERDAY.isoformat()).measured == 8 * 3000

    result = await ask(hass_ws_client, start="2026-06-15", end=TODAY.isoformat())
    (kept,) = result["period"]["days"]
    assert kept["day"] == YESTERDAY.isoformat()
    assert (kept["house"], kept["cost"], kept["earned"]) == (16800, 2.64, 1.2)
    assert result["period"]["sums"]["saved"] == 2.4
    assert result["period"]["first"] == YESTERDAY.isoformat()

    # Written beside the days, where an earlier version finds all it knows.
    await hass.config_entries.async_unload(config_entry.entry_id)
    data = hass_storage[KEY]["data"]
    earlier, damaged = History.from_dict(data)
    assert damaged == 0
    assert earlier.day(YESTERDAY.isoformat()).measured == 8 * 3000
    assert set(data) == {"units", "days", "energy", "energy_rests_on"}
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.runtime_data.history.energies.day("2026-06-20") == day


async def test_an_old_file_loads(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_storage: dict
) -> None:
    hass_storage[KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": KEY,
        "data": {"units": ["back"], "days": {"2026-06-19": ";7"}},
    }
    await set_up(hass, config_entry, SIGNED)
    history = config_entry.runtime_data.history
    assert history.days.day("2026-06-19") == Day(panels={"back": 7})
    assert len(history.energies) == 0


@pytest.mark.parametrize(
    ("day", "hours"),
    [
        (date(2026, 3, 29), 23),
        (date(2026, 10, 25), 25),
        (date(2026, 12, 31), 24),
        (date(2028, 2, 29), 24),
    ],
)
async def test_days_of_every_length(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    day: date,
    hours: int,
) -> None:
    after = day + ONE_DAY
    freezer.move_to(midnight(after) + 12 * HOUR)
    record(hass, HOUSE, midnight(day) - ONE_DAY, dt_util.utcnow(), 600)
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    kept = config_entry.runtime_data.history.energies
    assert kept.day(day.isoformat()).house == hours * 600
    assert (after - 2 * ONE_DAY).isoformat() in kept
    result = await answer(config_entry)
    assert len(result["today"]["hours"]) == 12
    assert result["today"]["sums"]["house"] == 12 * 600
    # And seen from that day itself.
    freezer.move_to(midnight(day) + HOUR)
    result = await answer(config_entry)
    assert len(result["expected"]["hours"]) == hours + 24
    assert {h["house"] for h in result["expected"]["hours"]} == {600}


async def test_hours_without_five_minutes_take_the_mean(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    start, end = midnight(YESTERDAY), midnight(TODAY)
    panels(hass, start, end)
    record(hass, METER, start, end, both_ways, fine=False)
    await set_up(
        hass, config_entry, {"grid_power_entity": METER, "grid_positive": "buys"}
    )
    day = config_entry.runtime_data.history.energies.day(YESTERDAY.isoformat())
    # What went up and down within the hour is gone, the house is right.
    assert (day.imported, day.exported) == (16 * 400, 8 * 1200)
    assert day.house == 16 * 400 + 8 * 1800


async def test_half_a_day_is_no_day(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    start = midnight(YESTERDAY)
    record(hass, HOUSE, start + 3 * HOUR, midnight(TODAY), 500)
    record(hass, HOUSE, start - ONE_DAY, start - 2 * HOUR, 500)
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    kept = config_entry.runtime_data.history.energies
    assert YESTERDAY.isoformat() not in kept
    # Two hours may be missing.
    assert kept.day("2026-06-19").house == 22 * 500


async def test_other_sensors_read_the_last_days_anew(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    record(hass, METER, midnight(YESTERDAY), midnight(TODAY), 100)
    grid = {"grid_power_entity": METER, "grid_positive": "sells", "buy_price": 0.3}
    await set_up(hass, config_entry, grid)
    day = YESTERDAY.isoformat()
    assert config_entry.runtime_data.history.energies.day(day).exported == 2400

    async def change(**more: Any) -> DayEnergy:
        hass.config_entries.async_update_entry(
            config_entry,
            options={**config_entry.options, "energy": grid | more},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        return config_entry.runtime_data.history.energies.day(day)

    value = await change(grid_positive="buys")
    assert (value.imported, value.exported, value.cost) == (2400, 0, 72)
    # Another price counts from now on: that day was paid at the old one.
    assert (await change(grid_positive="buys", buy_price=0.5)).cost == 72


async def test_a_price_that_changes(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    start = midnight(TODAY)
    freezer.move_to(start - HOUR)
    state(hass, TARIFF, 10, "ct/kWh")
    await hass.async_block_till_done()
    freezer.move_to(start + 5.5 * HOUR)
    state(hass, TARIFF, 30, "ct/kWh")
    await async_wait_recording_done(hass)
    freezer.move_to(start + 8 * HOUR)
    record(hass, METER, start, start + 8 * HOUR, 1000)
    await set_up(
        hass,
        config_entry,
        {
            "grid_power_entity": METER,
            "grid_positive": "buys",
            "buy_price_entity": TARIFF,
        },
    )
    today = (await answer(config_entry))["today"]
    assert [h["buy"] for h in today["hours"]] == [0.1] * 5 + [0.2] + [0.3] * 2
    assert today["sums"]["cost"] == 1.3


# --- Today and what is to come ------------------------------------------------


async def test_today_ends_with_the_hour_that_runs(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    now = midnight(TODAY) + 10.5 * HOUR + timedelta(minutes=1)
    freezer.move_to(now)
    start, end = midnight(TODAY), now - timedelta(minutes=1)
    # The mean of the last hour comes later than its five minutes.
    panels(hass, start, end)
    record(hass, METER, start, end, by_day(-600))
    record(hass, BATTERY, start, end, by_day(400))
    record(hass, SOC, start, end, lambda at: 20 + at.hour, unit="%")
    await set_up(hass, config_entry, SIGNED)
    result = await answer(config_entry)
    hours = result["today"]["hours"]
    assert len(hours) == 11
    assert hours[0]["start"] == "2026-06-20T23:00:00+00:00"
    assert hours[0]["sun"] == 0
    assert hours[0]["percent"] == 20
    assert {k: hours[9][k] for k in FLOWS} == {
        "sun": 3000,
        "house": 2000,
        "imported": 0,
        "exported": 600,
        "charged": 400,
        "discharged": 0,
        "from_sun": 2000,
        "from_battery": 0,
        "from_grid": 0,
    }
    # Half of it is over.
    assert (hours[10]["sun"], hours[10]["house"]) == (1500, 1000)
    sums = result["today"]["sums"]
    assert (sums["house"], sums["exported"], sums["earned"]) == (3000, 900, 0.09)
    # Today so far is part of a period that reaches to it.
    (day,) = result["period"]["days"]
    assert (day["day"], day["house"]) == (TODAY.isoformat(), 3000)

    # Asked again at once, nothing is read.
    with patch.object(statistics, "statistics_during_period") as query:
        await answer(config_entry)
        query.assert_not_called()


def sunny(entry: MockConfigEntry, watts: float = 4000, today: date = TODAY) -> None:
    """A forecast of ``watts`` from 9 to 17 for today and tomorrow."""
    curves = []
    for day in (today, today + ONE_DAY):
        start = midnight(day).astimezone(UTC)
        curve = {}
        # 92 or 100 quarters where the clocks change.
        quarters = (midnight(day + ONE_DAY) - start) // timedelta(minutes=15)
        for n in range(quarters):
            at = start + n * timedelta(minutes=15)
            lit = 9 <= dt_util.as_local(at).hour < 17
            curve[at] = {"roof": watts * lit}
        curves.append(curve)
    coordinator = entry.runtime_data.coordinator
    coordinator.data = replace(
        coordinator.data, forecast_energy=ForecastEnergy(None, None, None, *curves)
    )


async def test_what_is_expected_until_the_end_of_tomorrow(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    start, end = midnight(TODAY - 36 * ONE_DAY), midnight(TODAY)
    record(hass, HOUSE, start, end, 500, fine=False)
    record(hass, BATTERY, start, end, by_day(2000), fine=False)
    await set_up(hass, config_entry, SIGNED | {"house_power_entity": HOUSE})
    state(hass, SOC, 40, "%")

    result = (await ask(hass_ws_client))["expected"]
    # Without a forecast only the usual consumption.
    assert {h["house"] for h in result["hours"]} == {500}
    assert result["usual"]["today"] == {"weekdays": 5, "recent": 7}
    assert result["until"] is result["full_at"] is None
    assert result["left_over"] == {"today": None, "tomorrow": None}

    sunny(config_entry)
    result = (await ask(hass_ws_client))["expected"]
    hours = result["hours"]
    assert len(hours) == 48
    # It is 13:00 in London. What is over has no outlook, but its forecast.
    assert hours[12]["sun"] == 4000
    assert hours[12]["percent"] is None
    # 3500 W are over, 2000 W fit: 6 kWh in three hours.
    assert hours[13]["percent"] == 60
    assert hours[13]["exported"] == 1500
    assert result["full_at"] == "2026-06-21T15:00:00+00:00"
    assert result["left_over"]["today"] == 3 * 1500 + 3500
    # 9 kWh above the reserve last 18 hours: until the sun is back.
    assert result["empty_at"] is None
    assert hours[24 + 8]["percent"] == 20
    assert result["until"] == "2026-06-22T23:00:00+00:00"
    assert result["left_over"]["tomorrow"] == 8 * 3500 - 8000

    # Empty before the morning, and then the grid.
    state(hass, SOC, 15, "%")
    sunny(config_entry, 0)
    result = (await ask(hass_ws_client))["expected"]
    assert result["empty_at"] == "2026-06-21T13:00:00+00:00"
    assert result["hours"][14]["imported"] == 500

    # Something of the battery is unknown: no guess.
    state(hass, SOC, "unavailable", "%")
    result = (await ask(hass_ws_client))["expected"]
    assert result["until"] is result["left_over"]["tomorrow"] is None


async def test_left_over_without_a_battery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    record(hass, HOUSE, midnight(YESTERDAY), midnight(TODAY), 500, fine=False)
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    sunny(config_entry)
    result = (await ask(hass_ws_client))["expected"]
    assert result["left_over"] == {"today": 4 * 3500, "tomorrow": 8 * 3500}
    assert {h["percent"] for h in result["hours"]} == {None}


async def test_paid_off(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    await set_up(
        hass,
        config_entry,
        SIGNED | {"plant_cost": 7300, "plant_since": "2025-06-21"},
    )
    history = config_entry.runtime_data.history
    for n in range(1, 366):
        day = (TODAY - n * ONE_DAY).isoformat()
        history.days.measure(day, {"back": 9000}, TODAY.isoformat())
        history.async_keep_energy(
            date.fromisoformat(day), DayEnergy(earned=50, saved=150)
        )
    value = (await ask(hass_ws_client))["paid_off"]
    assert value == {
        "cost": 7300,
        "brought": 730,
        "days": 365,
        "estimated": 0,
        "share": 0.1,
        "about": (TODAY + 3285 * ONE_DAY).isoformat(),
    }


# --- What must not happen -----------------------------------------------------


async def test_nothing_private_in_diagnostics_or_logs(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Neither a value nor the name of a sensor, only what is set."""
    private = {
        "house_power_entity": "sensor.secret_house",
        **{k: v for k, v in SIGNED.items() if "price" not in k},
        "battery_capacity": 7.771,
        "battery_reserve": 17,
        "buy_price": 0.3171,
        "sell_price_entity": "sensor.secret_tariff",
        "plant_cost": 31713,
        "plant_since": "2019-03-17",
    }
    start = midnight(YESTERDAY)
    record(hass, "sensor.secret_house", start, NOON, 717.1)
    record(hass, METER, start, NOON, 313.3)
    with caplog.at_level(logging.DEBUG, logger="custom_components.bright_side"):
        await set_up(hass, config_entry, private)
        state(hass, "sensor.secret_house", 717.1)
        state(hass, METER, 313.3)
        state(hass, SOC, 71.7, "%")
        await ask(hass_ws_client)
        # A failure as well: a foreign error may carry anything.
        config_entry.runtime_data.energy._today = None
        config_entry.runtime_data.energy._past.clear()
        with patch.object(
            statistics, "statistics_during_period", side_effect=OSError("717.1")
        ):
            result = await ask(hass_ws_client)
            await config_entry.runtime_data.energy.async_read_recent()
        assert result["today"] is None
    told = [
        r.getMessage() for r in caplog.records if r.name.startswith("custom_components")
    ]
    assert "Statistics of house, grid and battery not read: OSError" in told

    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["entry"]["options"]["energy"] == dict.fromkeys(private, True)
    assert diagnostics["history"]["energy_days"] == 1
    for text in (json.dumps(diagnostics, default=str), "\n".join(told)):
        for secret in (
            *("717", "313.3", "71.7", "7.771", "0.3171", "31713", "2019-03", "secret"),
            str(round(24 * 717.1)),
        ):
            assert secret not in text


async def test_no_action_of_anybody_is_called(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    called = async_capture_events(hass, EVENT_CALL_SERVICE)
    await set_up(hass, config_entry, SIGNED | {"plant_cost": 1000})
    state(hass, METER, -3000)
    await ask(hass_ws_client)
    await hass.async_block_till_done()
    assert called == []


async def test_readers_may_ask_and_periods_are_checked(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    await set_up(hass, config_entry, SIGNED)
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id({"type": "bright_side/energy"})
    assert (await client.receive_json())["success"]
    for start, end in (("2026-06-21", "2026-06-20"), ("2020-01-01", "2026-06-20")):
        await client.send_json_auto_id(
            {"type": "bright_side/energy", "start": start, "end": end}
        )
        assert (await client.receive_json())["error"]["code"] == "invalid_format"
    await client.send_json_auto_id({"type": "bright_side/energy", "entry_id": "x"})
    assert (await client.receive_json())["error"]["code"] == "not_found"


async def test_a_sensor_without_statistics_is_named(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    record(hass, METER, midnight(TODAY), NOON, 100)
    await set_up(hass, config_entry, SIGNED)
    result = await ask(hass_ws_client)
    assert result["statistics"] == {
        "available": True,
        "missing": ["battery", "percent"],
    }


def test_the_signature_follows_what_the_days_rest_on() -> None:
    of = Sensors.of(SIGNED)
    assert Sensors.of(SIGNED | {"buy_price": 9}).signature == of.signature
    for other in (
        {"grid_positive": "sells"},
        {"battery_power_entity": "sensor.other"},
        {"house_power_entity": HOUSE},
    ):
        assert Sensors.of(SIGNED | other).signature != of.signature


# --- The suggestion for the battery (ADR-0016) ---------------------------------


async def suggesting(
    hass: HomeAssistant, entry: MockConfigEntry, **options: Any
) -> dict[str, Any]:
    """36 days of a house that uses 500 W, and a forecast."""
    start, end = midnight(TODAY - 36 * ONE_DAY), midnight(TODAY)
    record(hass, HOUSE, start, end, 500, fine=False)
    record(hass, BATTERY, start, end, by_day(2000), fine=False)
    given = SIGNED | {"house_power_entity": HOUSE} | options
    await set_up(
        hass, entry, {key: v for key, v in given.items() if v is not None}
    )
    sunny(entry)
    state(hass, SOC, 100, "%")
    state(hass, HOUSE, 500)
    state(hass, BATTERY, 0)
    state(hass, METER, 0)
    return await answer(entry)


async def test_show_says_nothing_about_a_suggestion(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    result = await suggesting(hass, config_entry)
    assert "suggestion" not in result
    assert "battery_mode" not in result["set"]


async def test_a_fixed_price_to_sell_at_is_worth_it(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    result = await suggesting(
        hass, config_entry, battery_mode="suggest", buy_price=0.2, sell_price=0.9
    )
    assert result["set"]["battery_mode"] == "suggest"
    said = result["suggestion"]
    assert said["state"] == "suggest"
    assert said["gain"] > 0.2
    assert {s["action"] for s in said["stretches"]} <= {"sell", "charge", "keep"}
    assert len(said["stretches"]) <= 2
    # Reading only.
    assert not events


async def test_flat_prices_leave_the_battery_alone(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    result = await suggesting(hass, config_entry, battery_mode="suggest")
    assert result["suggestion"] == {
        "state": "leave",
        "missing": None,
        "gain": None,
        "stretches": [],
        "prices": "fixed",
    }


async def test_a_price_from_a_sensor_needs_three_days(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    result = await suggesting(
        hass,
        config_entry,
        battery_mode="suggest",
        sell_price=None,
        sell_price_entity=TARIFF,
    )
    assert result["suggestion"]["missing"] == "price_history"

    # States of the five days before, then the next day asks anew.
    for back in range(5, 0, -1):
        freezer.move_to(midnight(TODAY - back * ONE_DAY) + HOUR * 0)
        state(hass, TARIFF, 10 + back, "ct/kWh")
        await async_wait_recording_done(hass)
    freezer.move_to(NOON)
    state(hass, TARIFF, 10, "ct/kWh")
    await async_wait_recording_done(hass)
    config_entry.runtime_data.energy._daily = None
    said = (await answer(config_entry))["suggestion"]
    assert said["state"] in ("leave", "suggest")


@pytest.mark.parametrize(
    ("options", "missing"),
    [
        ({"sell_price": None}, "prices"),
        ({"battery_capacity": None}, "battery"),
        ({"house_power_entity": None, "grid_power_entity": None}, "house"),
    ],
)
async def test_what_is_missing_for_a_suggestion(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    options: dict,
    missing: str,
) -> None:
    result = await suggesting(hass, config_entry, battery_mode="suggest", **options)
    assert result["suggestion"]["missing"] == missing


# --- What the suggestion of a day would have brought ---------------------------

SELLING = SIGNED | {
    "house_power_entity": HOUSE,
    "battery_mode": "suggest",
    "buy_price": 0.2,
    "sell_price": 0.9,
}


async def held_at_night(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    day: date = TODAY,
) -> None:
    """Ten past midnight of ``day``, with all a suggestion needs."""
    freezer.move_to(midnight(day) + timedelta(minutes=10))
    start, end = midnight(day - 36 * ONE_DAY), midnight(day)
    record(hass, HOUSE, start, end, 500, fine=False)
    record(hass, BATTERY, start, end, by_day(2000), fine=False)
    await set_up(hass, entry, SELLING)
    sunny(entry, today=day)
    state(hass, SOC, 100, "%")
    for sensor, watts in ((HOUSE, 500), (BATTERY, 0), (METER, 0)):
        state(hass, sensor, watts)
    await entry.runtime_data.energy.async_hold_suggestion()


async def the_night_after(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    day: date = TODAY,
    **courses: Course,
) -> dict[str, Any]:
    """Record ``day``, let it be over, and ask what came of it."""
    start, end = midnight(day) - HOUR, midnight(day + ONE_DAY)
    freezer.move_to(end + timedelta(minutes=31))
    panels(hass, start, end)
    charge = lambda at: 50 if at.date() == day and at.hour == 23 else 100  # noqa: E731
    given = {HOUSE: 500, BATTERY: 0, METER: 100, SOC: charge} | courses
    for sensor, course in given.items():
        unit = "%" if sensor == SOC else "W"
        record(hass, sensor, start, end, course, unit=unit)
    await async_wait_recording_done(hass)
    await entry.runtime_data.energy.async_read_recent()
    result = await entry.runtime_data.energy.async_answer(day, day)
    return json.loads(json.dumps(result))


@pytest.mark.parametrize(
    ("day", "length"),
    [(TODAY, 24), (date(2026, 3, 29), 23), (date(2026, 10, 25), 25)],
)
async def test_a_day_is_held_and_compared(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    day: date,
    length: int,
) -> None:
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    await held_at_night(hass, config_entry, freezer, day)
    held = config_entry.runtime_data.history.compared.held(day.isoformat())
    assert len(held.plan) == length
    assert any(action != "self" for action, _ in held.plan)

    # A restart keeps what was said, and does not say it anew.
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.runtime_data.history.compared.held(day.isoformat()) == held

    result = await the_night_after(hass, config_entry, freezer, day)
    (found,) = result["compared"]
    assert found["day"] == day.isoformat()
    # Kept from 17 to 24 to be sold tomorrow: 3.5 kWh are bought at 0.2, and
    # what stays in the battery counts at 0.18 on the day itself.
    if day == TODAY:
        assert found["gain"] == round(3.5 * (0.18 - 0.2), 2)
    assert found["gain"] != 0
    assert found["gain"] == pytest.approx(
        found["suggested"]["worth"] - found["alone"]["worth"], abs=0.011
    )
    # Really: 100 W bought all day at 0.2, and 4 kWh above the reserve at 0.18.
    assert found["actual"] == {
        "worth": round(4 * 0.18 - length * 0.1 * 0.2, 2),
        "imported": None,
        "exported": None,
    }
    # The next day may be watched by now, this one no longer.
    assert day.isoformat() not in config_entry.runtime_data.history.compared.waiting()
    assert not events


async def test_a_day_with_a_gap_is_counted_as_not_compared(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await held_at_night(hass, config_entry, freezer)
    gap = lambda at: None if (at.hour, at.minute) == (13, 5) else 100  # noqa: E731
    result = await the_night_after(hass, config_entry, freezer, **{METER: gap})
    assert result["compared"] == [{"day": TODAY.isoformat(), "gain": None}]


async def test_changed_settings_are_not_compared(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await held_at_night(hass, config_entry, freezer)
    options = {**config_entry.options, "energy": SELLING | {"sell_price": 0.5}}
    hass.config_entries.async_update_entry(config_entry, options=options)
    await hass.async_block_till_done(wait_background_tasks=True)
    result = await the_night_after(hass, config_entry, freezer)
    assert result["compared"] == [{"day": TODAY.isoformat(), "gain": None}]


async def test_only_the_first_hour_of_a_day_holds(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await suggesting(hass, config_entry, battery_mode="suggest", sell_price=0.9)
    history = config_entry.runtime_data.history
    energy = config_entry.runtime_data.energy
    # A start in the middle of the first day counts for nothing.
    await energy.async_hold_suggestion()
    assert not history.compared
    freezer.move_to(midnight(TODAY + ONE_DAY) + timedelta(minutes=4))
    await energy.async_hold_suggestion()
    assert not history.compared
    # Without a forecast for the day after there is no suggestion: watched only.
    freezer.move_to(midnight(TODAY + ONE_DAY) + timedelta(minutes=5))
    await energy.async_hold_suggestion()
    day = (TODAY + ONE_DAY).isoformat()
    assert history.compared.waiting() == [day]
    assert history.compared.held(day) is None
    # One that comes after one o'clock is too late.
    sunny(config_entry, today=TODAY + ONE_DAY)
    state(hass, SOC, 100, "%")
    freezer.move_to(midnight(TODAY + ONE_DAY) + HOUR)
    await energy.async_hold_suggestion()
    assert history.compared.held(day) is None


async def test_show_holds_nothing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    result = await suggesting(hass, config_entry)
    freezer.move_to(midnight(TODAY + ONE_DAY) + timedelta(minutes=10))
    await config_entry.runtime_data.energy.async_hold_suggestion()
    assert not config_entry.runtime_data.history.compared
    assert "compared" not in result


async def test_a_comparison_tells_nothing_private(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="custom_components.bright_side"):
        await held_at_night(hass, config_entry, freezer)
        result = await the_night_after(hass, config_entry, freezer)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    told = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("custom_components")
    )
    found = result["compared"][0]
    for text in (json.dumps(diagnostics, default=str), told):
        for secret in ("compare", "waiting", str(found["suggested"]["worth"])):
            assert secret not in text


# --- Older days, with a fetch of the past -------------------------------------


async def fetch_past(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.runtime_data.history.async_fetch(False)
    await hass.async_block_till_done(wait_background_tasks=True)
    fetch = entry.runtime_data.history.fetch
    assert (fetch.error, fetch.finished, fetch.done) == (None, True, fetch.of)


def older(hass: HomeAssistant, first: date, last: date, **sensors: Course) -> None:
    """Panels and hourly means only, as they are left of days long ago."""
    start, end = midnight(first), midnight(last + ONE_DAY)
    panels(hass, start, end)
    for sensor, course in sensors.items():
        record(hass, f"sensor.{sensor}", start, end, course, fine=False)


GRID = {"grid_power_entity": METER, "grid_positive": "buys", "buy_price": 0.3}


async def test_a_fetch_brings_the_energies_of_the_days_before(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict,
) -> None:
    first = TODAY - 40 * ONE_DAY
    older(hass, first, YESTERDAY, meter=both_ways)
    await set_up(hass, config_entry, GRID)
    history = config_entry.runtime_data.history
    # The night reads the last 7 days, with their prices.
    assert len(history.energies) == 7
    client = await hass_ws_client()

    async def to_fetch() -> bool:
        await client.send_json_auto_id({"type": "bright_side/history"})
        return (await client.receive_json())["result"]["energy_to_fetch"]

    # Of the panels, 35 days were read by themselves.
    assert await to_fetch()
    await fetch_past(hass, config_entry)
    assert len(history.energies) == 40
    old = history.energies.day(first.isoformat())
    # One sensor for both ways and only the hourly mean: too small, and marked.
    assert (old.imported, old.exported, old.rough) == (16 * 400, 8 * 1200, 1)
    assert old.house == 16 * 400 + 8 * 1800
    assert (old.cost, old.earned, old.saved) == (None, None, None)
    recent = history.energies.day(YESTERDAY.isoformat())
    assert recent.cost is not None
    assert not await to_fetch()

    result = await ask(hass_ws_client, start=first.isoformat(), end=TODAY.isoformat())
    days = result["period"]["days"]
    assert days[0]["rough"] is True
    assert days[0]["cost"] is None
    assert "rough" not in result["period"]["sums"]
    assert result["period"]["first"] == first.isoformat()

    await hass.config_entries.async_unload(config_entry.entry_id)
    data = hass_storage[KEY]["data"]
    assert data["energy"][first.isoformat()].endswith(",,,,1")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not config_entry.runtime_data.history.energy_to_fetch


@pytest.mark.parametrize(
    "energy",
    [
        {"house_power_entity": HOUSE},
        {"grid_import_entity": "sensor.bought", "grid_export_entity": "sensor.sold"},
    ],
)
async def test_without_a_sensor_for_both_ways_no_day_is_rough(
    hass: HomeAssistant, config_entry: MockConfigEntry, energy: dict[str, Any]
) -> None:
    first = TODAY - 10 * ONE_DAY
    older(hass, first, YESTERDAY, house=600, bought=500, sold=100)
    await set_up(hass, config_entry, energy)
    await fetch_past(hass, config_entry)
    day = config_entry.runtime_data.history.energies.day(first.isoformat())
    assert day.house is not None
    assert day.rough is None


async def test_a_fetch_overwrites_no_day(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_storage: dict
) -> None:
    first = TODAY - 10 * ONE_DAY
    older(hass, first, YESTERDAY, house=600)
    hass_storage[KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": KEY,
        "data": {"units": [], "days": {}, "energy": {first.isoformat(): "7"}},
    }
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    await fetch_past(hass, config_entry)
    kept = config_entry.runtime_data.history.energies
    assert kept.day(first.isoformat()) == DayEnergy(house=7)
    assert kept.day((first + ONE_DAY).isoformat()).house == 24 * 600


async def test_a_month_without_statistics_of_the_house(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Nothing is kept of it, and it is not offered again with these sensors."""
    older(hass, date(2026, 4, 1), YESTERDAY)
    record(hass, HOUSE, midnight(date(2026, 6, 1)), midnight(TODAY), 600, fine=False)
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    history = config_entry.runtime_data.history
    await fetch_past(hass, config_entry)
    assert next(iter(history.energies)) == "2026-06-01"
    assert not history.energy_to_fetch
    # Other sensors may have what these did not.
    history.energy_fetched = ["another"]
    assert history.energy_to_fetch


async def test_an_older_day_without_feeding_in_knows_no_money(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Nothing fed in earned 0 at any price, which is not what the day brought."""
    first = TODAY - 10 * ONE_DAY
    older(hass, first, YESTERDAY, meter=700)
    await set_up(hass, config_entry, GRID | {"sell_price": 0.1})
    await fetch_past(hass, config_entry)
    old = config_entry.runtime_data.history.energies.day(first.isoformat())
    assert old.exported == 0
    assert (old.cost, old.earned, old.saved, old.brought) == (None,) * 4


async def test_days_by_earlier_rules_are_read_anew(
    hass: HomeAssistant, config_entry: MockConfigEntry, hass_storage: dict
) -> None:
    older(hass, TODAY - 10 * ONE_DAY, YESTERDAY, house=600)
    sensors = {"house_power_entity": HOUSE}
    long_ago = (TODAY - 9 * ONE_DAY).isoformat()
    hass_storage[KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": KEY,
        "data": {
            "units": [],
            "days": {},
            "energy": {YESTERDAY.isoformat(): "7", long_ago: "7"},
            "energy_rests_on": Sensors.of(sensors).signature,
        },
    }
    await set_up(hass, config_entry, sensors)
    kept = config_entry.runtime_data.history.energies
    assert kept.day(YESTERDAY.isoformat()).house == 24 * 600
    assert kept.day(long_ago).house == 7


@pytest.mark.parametrize(
    ("day", "hours"), [(date(2026, 3, 29), 23), (date(2025, 10, 26), 25)]
)
async def test_an_older_day_of_23_or_25_hours(
    hass: HomeAssistant, config_entry: MockConfigEntry, day: date, hours: int
) -> None:
    older(hass, day - ONE_DAY, day + ONE_DAY, house=600)
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    await fetch_past(hass, config_entry)
    kept = config_entry.runtime_data.history.energies
    assert kept.day(day.isoformat()).house == hours * 600


async def test_an_interrupted_fetch_goes_on(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    older(hass, date(2026, 4, 1), YESTERDAY, house=600)
    await set_up(hass, config_entry, {"house_power_entity": HOUSE})
    history = config_entry.runtime_data.history
    energy = config_entry.runtime_data.energy
    real = energy.async_read_past
    months: list[date] = []

    async def stop_after_one(days: Any) -> bool:
        months.append(max(days))
        history.async_stop_fetch()
        return await real(days)

    with patch.object(energy, "async_read_past", stop_after_one):
        history.async_fetch(False)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert not history.fetch.finished
    assert history.fetch.done < history.fetch.of
    # The newest month first.
    assert months == [YESTERDAY - 7 * ONE_DAY]
    assert "2026-06-01" in history.energies
    assert "2026-05-31" not in history.energies
    assert history.energy_to_fetch
    await fetch_past(hass, config_entry)
    assert "2026-04-01" in history.energies
    assert len(history.energies) == (TODAY - date(2026, 4, 1)).days


async def test_a_fetch_tells_nothing_private(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    older(hass, TODAY - 10 * ONE_DAY, YESTERDAY, secret_house=717.1)
    with caplog.at_level(logging.DEBUG, logger="custom_components.bright_side"):
        await set_up(hass, config_entry, {"house_power_entity": "sensor.secret_house"})
        await fetch_past(hass, config_entry)
    told = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("custom_components")
    )
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["history"]["energy_days"] == 10
    for text in (told, json.dumps(diagnostics, default=str)):
        for secret in ("secret", "717", str(round(24 * 717.1))):
            assert secret not in text


# --- Prices the sensor names ahead (ADR-0016) ------------------------------------


def listed(now_price: float = 10.0) -> dict[str, Any]:
    """Hourly prices of today and tomorrow in ct, ``now_price`` in every hour today."""
    start = midnight(TODAY).astimezone(UTC)
    return {
        "unit_of_measurement": "ct/kWh",
        "prices": [
            {
                "start": (start + n * HOUR).isoformat(),
                "price": now_price if n < 24 else 40.0,
            }
            for n in range(48)
        ],
    }


@pytest.mark.parametrize(("state_now", "hours"), [("10.0", 34), ("12.0", 0)])
async def test_known_prices_are_answered(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    state_now: str,
    hours: int,
) -> None:
    freezer.move_to(NOON)
    await set_up(
        hass,
        config_entry,
        SIGNED | {"buy_price": None, "buy_price_entity": TARIFF},
    )
    hass.states.async_set(TARIFF, state_now, listed())
    known = (await answer(config_entry))["known"]
    # From 14:00 to the end of tomorrow; another state than the list says: none.
    assert len(known) == hours
    if hours:
        # Converted like the state, and the fixed price of the other filled in.
        assert known[0] == {
            "start": "2026-06-21T13:00:00+00:00",
            "buy": 0.1,
            "sell": 0.1,
        }
        assert known[-1]["buy"] == 0.4


async def test_a_suggestion_needs_no_week_when_the_prices_are_known(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(NOON)
    result = await suggesting(
        hass,
        config_entry,
        battery_mode="suggest",
        buy_price=None,
        buy_price_entity=TARIFF,
    )
    assert result["suggestion"]["missing"] == "prices" or result["suggestion"][
        "missing"
    ] == "price_history"

    hass.states.async_set(TARIFF, "10.0", listed())
    said = (await answer(config_entry))["suggestion"]
    assert said["state"] in ("leave", "suggest")
    assert said["prices"] == "known"


def test_past_prices_only_stand_in_where_none_is_known() -> None:
    at = midnight(TODAY).astimezone(UTC)
    sensor = Setting(entity=TARIFF)
    assert _price(sensor, 0.5, {at: 0.2}, {3: 0.9}, at, 3, False) == (0.2, "known")
    assert _price(sensor, 0.5, {}, {3: 0.9}, at, 3, False) == (0.9, "past")
    assert _price(sensor, 0.5, {at: 0.2}, {}, at, 3, True) == (0.5, None)
    assert _price(Setting(fixed=0.3), None, {}, {}, at, 3, False) == (0.3, None)
    assert [_source(s) for s in (set(), {"past"}, {"past", "known"})] == [
        "fixed",
        "past",
        "mixed",
    ]
