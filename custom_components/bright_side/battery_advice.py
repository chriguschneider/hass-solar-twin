"""What ``bright_side/energy`` suggests for the battery (ADR-0016).

Only in the mode *suggest*. It reads prices and gives the hours to
``engine/suggest.py``; it calls no action and switches nothing. Where something
is missing there is no suggestion, and the answer says what.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from statistics import median

from .engine.reserve import Battery, Coming
from .engine.suggest import Priced, Suggestion, suggest
from .flows import Setting

_HOUR = timedelta(hours=1)
# The price of an hour to come is the median of the same hour of these days.
PRICE_DAYS = 7
PRICE_DAYS_NEEDED = 3
# Fewer days say too little about what is usual.
USUAL_DAYS_NEEDED = 3

# Local hour of the day -> price.
type Daily = Mapping[int, float]
# Start of an hour in UTC -> price.
type Known = Mapping[datetime, float]


def daily_prices(
    mean: Callable[[datetime, datetime], float | None],
    start: datetime,
    end: datetime,
    zone: tzinfo,
) -> dict[int, float]:
    """The median price of every hour of the day, from the days of a time."""
    seen: dict[int, dict[date, list[float]]] = {}
    at = start
    while at < end:
        if (value := mean(at, at + _HOUR)) is not None:
            local = at.astimezone(zone)
            # The hour that comes twice when the clocks go back is one day's.
            seen.setdefault(local.hour, {}).setdefault(local.date(), []).append(value)
        at += _HOUR
    return {
        hour: median(sum(v) / len(v) for v in days.values())
        for hour, days in seen.items()
        if len(days) >= PRICE_DAYS_NEEDED
    }


@dataclass(frozen=True, slots=True)
class Wanted:
    """What a suggestion needs beyond the hours to come, taken on the loop."""

    buy: Setting
    sell: Setting
    # The prices right now, and of sensors those of the days before.
    buy_now: float | None
    sell_now: float | None
    buy_daily: Daily
    sell_daily: Daily
    # The charge has not reported for a while.
    late: bool
    # What the sensors themselves name for hours to come, by the hour in UTC.
    buy_known: Known = field(default_factory=dict)
    sell_known: Known = field(default_factory=dict)


class Memo:
    """The last suggestion, so the search does not run for every question."""

    kept: tuple[tuple, dict] | None = None


def _price(
    setting: Setting, now: float | None, known: Known, daily: Daily, at: datetime,
    hour: int, running: bool,
) -> tuple[float | None, str | None]:
    """The price of an hour, and where that of a sensor comes from.

    Known ahead before usual: ``daily`` only stands in for what no sensor names.
    """
    if setting.entity is None:
        return setting.fixed, None
    if running and now is not None:
        return now, None
    if (value := known.get(at)) is not None:
        return value, "known"
    return daily.get(hour), "past"


def _source(sources: set[str]) -> str:
    """Where the prices to come are from: fixed, known, past or mixed."""
    if len(sources) > 1:
        return "mixed"
    return next(iter(sources), "fixed")


def _without(missing: str) -> dict:
    return {"state": "unknown", "missing": missing, "gain": None, "stretches": []}


def _key(battery: Battery, hours: Sequence[Priced]) -> tuple:
    """What a suggestion rests on, coarse enough to hold for a while.

    The charge to 1 %, the sun and the house of an hour to 100 Wh, also of the
    hour that runs, whose rest gets shorter with every question.
    """
    coming = []
    for hour in hours:
        start, end = hour.coming.start, hour.coming.end
        whole = (end - start) / _HOUR
        assert hour.coming.sun is not None and hour.coming.house is not None
        sun, house = (
            round(wh / whole / 100) for wh in (hour.coming.sun, hour.coming.house)
        )
        coming.append((end, sun, house, hour.buy, hour.sell))
    return (
        battery.capacity,
        round(battery.charge / battery.capacity * 100),
        battery.reserve,
        battery.charging,
        battery.discharging,
        *coming,
    )


def priced(
    wanted: Wanted,
    battery: Battery | None,
    coming: Sequence[Coming] | None,
    usual_days: Sequence[int],
    now: datetime,
    zone: tzinfo,
) -> tuple[Battery, list[Priced], set[str]] | str:
    """The battery, the hours to come with their prices and where those are from.

    Or what is missing for a suggestion.
    """
    if coming is None:
        return "house"
    if battery is None:
        return "battery"
    if wanted.late:
        return "late"
    if any(s.kind is None for s in (wanted.buy, wanted.sell)):
        return "prices"
    if not coming or any(hour.sun is None for hour in coming):
        return "forecast"
    if min(usual_days) < USUAL_DAYS_NEEDED or any(h.house is None for h in coming):
        return "usual"
    hours = []
    sources: set[str] = set()
    for hour in coming:
        clock = hour.start.astimezone(zone).hour
        running = hour.start <= now
        buy, bought = _price(
            wanted.buy, wanted.buy_now, wanted.buy_known, wanted.buy_daily,
            hour.start, clock, running,
        )  # fmt: skip
        sell, sold = _price(
            wanted.sell, wanted.sell_now, wanted.sell_known, wanted.sell_daily,
            hour.start, clock, running,
        )  # fmt: skip
        if buy is None or sell is None:
            return "price_history"
        sources |= {source for source in (bought, sold) if source}
        hours.append(Priced(hour, buy, sell))
    return battery, hours, sources


def advice(
    wanted: Wanted,
    battery: Battery | None,
    coming: Sequence[Coming] | None,
    usual_days: Sequence[int],
    now: datetime,
    zone: tzinfo,
    memo: Memo | None = None,
) -> dict:
    """The part ``suggestion`` of the answer.

    ``coming`` are the hours until the end of tomorrow, None while the
    consumption is not set up, and ``usual_days`` how many days the usual
    consumption of today and tomorrow rests on.
    """
    found = priced(wanted, battery, coming, usual_days, now, zone)
    if isinstance(found, str):
        return _without(found)
    battery, hours, sources = found
    prices = _source(sources)
    if memo is None:
        return _said(suggest(battery, hours)) | {"prices": prices}
    # One pair that is replaced, never changed: answers run beside each other.
    key = _key(battery, hours)
    if (kept := memo.kept) is None or kept[0] != key:
        kept = memo.kept = key, _said(suggest(battery, hours))
    return kept[1] | {"prices": prices}


def _said(found: Suggestion | None) -> dict:
    if found is None:
        return {"state": "leave", "missing": None, "gain": None, "stretches": []}
    return {
        "state": "suggest",
        "missing": None,
        "gain": round(found.gain, 2),
        "stretches": [
            {
                "action": s.action,
                "start": s.start.isoformat(),
                "end": s.end.isoformat(),
                "energy": round(s.energy),
            }
            for s in found.stretches
        ],
    }
