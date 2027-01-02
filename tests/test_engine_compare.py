"""What the suggestion of a day would have brought (ADR-0016), counted by hand.

Everything is invented: a battery of 10 kWh with 1 kWh reserve and 5 kW, half
full at midnight, and a house that takes 1 kWh an hour while the sun is down.
A day of two or three hours stands for a day; only the number of hours counts.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from custom_components.bright_side.engine.compare import (
    Compared,
    Comparisons,
    Held,
    Measured,
    Outcome,
    compare,
)
from custom_components.bright_side.engine.energy_days import DayEnergy, EnergyDays
from custom_components.bright_side.engine.history import KEEP, History
from custom_components.bright_side.engine.suggest import CHARGE, SELF, SELL

from .test_engine_history import full

HOUR = timedelta(hours=1)
START = datetime(2026, 6, 20, tzinfo=UTC)
ITSELF, ALL = (SELF, 0.0), (SELL, 1.0)


def held(*plan: tuple[str, float]) -> Held:
    return Held("as set", 10_000, 1000, 5000, 5000, plan)


def hours(*given: tuple[float, float, float, float]) -> list[Measured]:
    """Of (sun, house, buy, sell); 500 Wh really came from the grid in each."""
    return [
        Measured(START + n * HOUR, sun, house, 500, 0, buy, sell)
        for n, (sun, house, buy, sell) in enumerate(given)
    ]


def test_the_suggestion_wins() -> None:
    day = hours((0, 1000, 0.2, 0.5), (0, 1000, 0.2, 0.1))
    found = compare(held(ALL, ITSELF), day, 50, 40)
    assert found is not None
    # Left in the battery is worth the lowest buying price less 10 %: 0.18.
    # By itself: 3 kWh left, 2 above the reserve.
    assert found.alone == Outcome(pytest.approx(2 * 0.18), 0, 0)
    # 4 kWh leave: 1 for the house, 3 sold at 0.5, less 10 % of what was sold
    # beyond itself. Then 1 kWh is bought at 0.2 and nothing is left.
    assert found.suggested == Outcome(pytest.approx(1.5 - 0.15 - 0.2), 1000, 3000)
    # Really: 1 kWh bought at 0.2, and 3 kWh above the reserve at the end.
    assert found.actual == Outcome(pytest.approx(-0.2 + 3 * 0.18))
    assert found.gain == 0.79


def test_the_suggestion_loses() -> None:
    # Selling at 0.1, and then buying at 0.5.
    day = hours((0, 1000, 0.2, 0.1), (0, 1000, 0.5, 0.1))
    found = compare(held(ALL, ITSELF), day, 50, 50)
    assert found is not None
    assert found.alone.worth == pytest.approx(0.36)
    assert found.suggested.worth == pytest.approx(0.3 - 0.03 - 0.5)
    assert found.gain == -0.59


@pytest.mark.parametrize(
    ("plan", "day"),
    [
        # Nothing suggested.
        ((ITSELF, ITSELF), ((0, 1000, 0.2, 0.5), (0, 1000, 0.2, 0.1))),
        # Selling was suggested, but the sun had power over.
        ((ALL, ALL), ((3000, 1000, 0.2, 0.5), (2000, 1000, 0.2, 0.1))),
    ],
)
def test_the_suggestion_does_not_matter(plan: tuple, day: tuple) -> None:
    found = compare(held(*plan), hours(*day), 50, 50)
    assert found is not None
    assert found.suggested == found.alone
    assert found.gain == 0


def test_next_to_no_difference_is_none() -> None:
    way = Outcome(1.0, 0, 0)
    assert Compared(way, way, replace(way, worth=1.04)).gain == 0
    assert Compared(way, way, replace(way, worth=0.96)).gain == 0
    assert Compared(way, way, replace(way, worth=1.05)).gain == 0.05


def test_charging_when_it_is_cheap() -> None:
    day = hours((0, 0, 0.1, 0), (0, 2000, 0.5, 0))
    found = compare(held((CHARGE, 0.5), ITSELF), day, 10, 10)
    assert found is not None
    # By itself the empty battery gives nothing: 2 kWh are bought at 0.5.
    assert found.alone.worth == pytest.approx(-1.0)
    # 2.5 kWh bought at 0.1, storing loses 10 % at 0.5, and 0.5 kWh are left.
    assert found.suggested.worth == pytest.approx(-0.25 - 0.125 + 0.5 * 0.09)
    assert found.suggested.imported == 2500
    assert found.gain == 0.67


@pytest.mark.parametrize("length", [23, 25])
def test_a_day_of_another_length(length: int) -> None:
    day = hours(*[(0, 100, 0.2, 0.1)] * length)
    found = compare(held(*[ITSELF] * length), day, 50, 20)
    assert found is not None
    assert found.alone.worth == pytest.approx((4000 - 100 * length) / 1000 * 0.18)
    # Another number of hours than was planned for is not compared.
    assert compare(held(*[ITSELF] * 24), day, 50, 20) is None


@pytest.mark.parametrize(
    "lacks",
    [
        {"sun": None},
        {"house": None},
        {"imported": None},
        {"exported": None},
        {"buy": None},
        {"sell": None},
        {"whole": False},
    ],
)
def test_a_day_that_lacks_something_is_not_compared(lacks: dict) -> None:
    day = hours((0, 1000, 0.2, 0.5), (0, 1000, 0.2, 0.1))
    day[1] = replace(day[1], **lacks)
    assert compare(held(ALL, ITSELF), day, 50, 40) is None


def test_without_a_charge_nothing_is_compared() -> None:
    day = hours((0, 1000, 0.2, 0.5))
    assert compare(held(ALL), day, None, 40) is None
    assert compare(held(ALL), day, 50, None) is None


# --- As it is kept -------------------------------------------------------------


def test_the_first_suggestion_stays() -> None:
    days = Comparisons()
    assert days.hold("2026-06-20", None)
    assert not days.hold("2026-06-20", None)
    assert days.hold("2026-06-20", held(ALL))
    assert not days.hold("2026-06-20", held(ITSELF))
    assert not days.hold("2026-06-20", None)
    assert days.held("2026-06-20") == held(ALL)
    days.settle("2026-06-20", None, "2026-06-21")
    assert not days.hold("2026-06-20", held(ALL))
    assert days.waiting() == []
    assert "2026-06-20" in days
    assert days.day("2026-06-20") is None


def test_round_trip() -> None:
    day = hours((0, 1000, 0.2, 0.5), (0, 1000, 0.2, 0.1))
    found = compare(held(ALL, ITSELF), day, 50, 40)
    days = Comparisons()
    days.settle("2026-06-19", found, "2026-06-21")
    days.settle("2026-06-18", None, "2026-06-21")
    plan = [ITSELF, ("keep", 0.0), (SELL, 0.25), (CHARGE, 0.75)]
    days.hold("2026-06-20", held(*plan))
    days.hold("2026-06-21", None)
    stored = json.loads(json.dumps(days.as_dict()))
    assert stored["days"]["2026-06-19"] == "34,36,115,0,0,1000,3000"
    assert stored["days"]["2026-06-18"] == ""
    assert stored["waiting"]["2026-06-20"]["plan"] == ".kaC"
    read, damaged = Comparisons.from_dict(stored)
    assert (damaged, read.as_dict()) == (0, stored)
    assert read.held("2026-06-20") == held(*plan)
    assert read.day("2026-06-19").gain == 0.79
    # A later version may keep more places.
    stored["days"]["2026-06-19"] += ",7"
    assert Comparisons.from_dict(stored)[0].day("2026-06-19").gain == 0.79


def test_what_is_damaged_goes_alone() -> None:
    good = {"of": "x", "battery": [1, 0, 1, 1], "plan": "."}
    read, damaged = Comparisons.from_dict(
        {
            "waiting": {
                "2026-06-20": good,
                "2026-06-21": good | {"plan": "?"},
                "x": None,
            },
            "days": {"2026-06-18": "", "2026-06-19": "1,2", "2026-06-17": 5},
        }
    )
    assert damaged == 4
    assert (read.waiting(), list(read)) == (["2026-06-20"], ["2026-06-18"])
    assert Comparisons.from_dict(None)[1] == 0
    assert Comparisons.from_dict(5)[1] == 1


def test_an_earlier_version_reads_the_file() -> None:
    days = Comparisons()
    days.settle("2026-06-19", None, "2026-06-21")
    stored = full(1).as_dict() | {"compare": days.as_dict()}
    history, damaged = History.from_dict(stored)
    assert (len(history), damaged) == (KEEP, 0)


def test_three_years_with_sixty_panels_and_all_stay_below_600_kb() -> None:
    """The budget of ADR-0015, with every day compared and a week waiting."""
    energies, days = EnergyDays(), Comparisons()
    largest = DayEnergy(*[99_999] * 8, 9999, 9999, 9999, 1)
    way = Outcome(-99.99, 99_999, 99_999)
    for n in range(KEEP):
        day = (date(2026, 1, 2) + timedelta(days=n)).isoformat()
        energies.put(day, largest, day)
        days.settle(day, Compared(way, way, way), day)
    for n in range(8):
        days.hold(f"2030-01-0{n + 1}", held(*[(CHARGE, 1.0)] * 25))
    together = full(60).as_dict() | {
        "energy": energies.as_dict(),
        "compare": days.as_dict(),
    }
    assert len(json.dumps(together)) < 600_000
    year = {d: days.as_dict()["days"][d] for d in list(days)[:365]}
    print(len(json.dumps(year)), len(json.dumps(together)))
