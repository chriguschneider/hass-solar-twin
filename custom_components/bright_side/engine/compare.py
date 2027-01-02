"""What the suggestion of a day would have brought, once the day is over (ADR-0016).

The suggestion that holds shortly after midnight is kept for its day. When the
day is over, three things are counted over its measured hours with the prices
that were paid: what really happened, what the battery would have done by itself
and what it would have done following the suggestion. The last two are
simulated alike, so that what the simulation gets wrong cancels out between
them. Nothing is estimated: a day that lacks something is not compared.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .history import KEEP
from .reserve import Battery, Coming
from .suggest import (
    CHARGE,
    SELF,
    SELL,
    SHARES,
    Action,
    Moved,
    Priced,
    Worth,
    act,
)
from .suggest import KEEP as KEEPING

_HOUR = timedelta(hours=1)
# A difference below this is none, in the currency: what ADR-0016 calls next to
# nothing. A choice, not measured.
NOTHING = 0.05
# Days that may wait to be compared; older ones are never read again.
_WAITING = 8

# One character per hour of the plan.
_CODES: dict[str, Action] = {
    ".": (SELF, 0.0),
    "k": (KEEPING, 0.0),
    **{code: (SELL, share) for code, share in zip("abcd", SHARES, strict=True)},
    **{code: (CHARGE, share) for code, share in zip("ABCD", SHARES, strict=True)},
}
_LETTERS = {action: code for code, action in _CODES.items()}


@dataclass(frozen=True, slots=True)
class Held:
    """What was suggested for a day, before it was known."""

    # The settings it was made with: with others the day is not compared.
    rests_on: str
    # Energies in Wh and greatest powers in W, as the suggestion counted them.
    capacity: float
    reserve: float
    charging: float
    discharging: float
    # One action for every hour of the day.
    plan: tuple[Action, ...]


@dataclass(frozen=True, slots=True)
class Measured:
    """An hour that is over: energies in Wh, prices per kWh."""

    start: datetime
    sun: float | None
    house: float | None
    imported: float | None
    exported: float | None
    buy: float | None
    sell: float | None
    # False where a sensor lacks a part of the hour.
    whole: bool = True


@dataclass(frozen=True, slots=True)
class Outcome:
    """One way the day went.

    ``worth`` is in the currency: earned less paid, plus what is left in the
    battery at the end, and for a simulation less what storing loses.
    """

    worth: float
    # Wh; None for what really happened, which is kept with the energies.
    imported: float | None = None
    exported: float | None = None


@dataclass(frozen=True, slots=True)
class Compared:
    actual: Outcome
    alone: Outcome
    suggested: Outcome

    @property
    def gain(self) -> float:
        """What following the suggestion brought over leaving the battery alone."""
        gain = round(self.suggested.worth - self.alone.worth, 2)
        return gain if abs(gain) >= NOTHING else 0.0


def _simulate(
    worth: Worth, hours: Sequence[Priced], plan: Iterable[Action]
) -> Outcome:
    battery = worth.battery
    charge, value = battery.charge, 0.0
    imported = exported = 0.0
    for hour, action in zip(hours, plan, strict=True):
        moved = act(battery, hour.coming, charge, action)
        alone = act(battery, hour.coming, charge, (SELF, 0.0))
        value += worth.hour(hour, moved, alone.battery)
        imported += moved.imported
        exported += moved.exported
        charge = moved.charge
    return Outcome(value + worth.end(charge), imported, exported)


def compare(
    held: Held,
    hours: Sequence[Measured],
    before: float | None,
    after: float | None,
) -> Compared | None:
    """The day of ``held``; None where something of it is missing.

    ``hours`` are all of the day, ``before`` and ``after`` the charge in percent
    at its start and at its end.
    """
    if before is None or after is None or len(hours) != len(held.plan):
        return None
    priced: list[Priced] = []
    for hour in hours:
        if (
            not hour.whole
            or hour.sun is None
            or hour.house is None
            or hour.imported is None
            or hour.exported is None
            or hour.buy is None
            or hour.sell is None
        ):
            return None
        coming = Coming(hour.start, hour.start + _HOUR, hour.sun, hour.house)
        priced.append(Priced(coming, hour.buy, hour.sell))
    battery = Battery(
        capacity=held.capacity,
        charge=held.capacity * min(max(before, 0.0), 100.0) / 100,
        reserve=held.reserve,
        charging=held.charging,
        discharging=held.discharging,
    )
    worth = Worth(battery, priced)
    # What really happened has its losses in what was measured.
    actual = worth.end(held.capacity * min(max(after, 0.0), 100.0) / 100)
    for hour, given in zip(priced, hours, strict=True):
        assert given.imported is not None and given.exported is not None
        actual += worth.money(hour, Moved(0.0, 0.0, given.imported, given.exported))
    return Compared(
        actual=Outcome(actual),
        alone=_simulate(worth, priced, [(SELF, 0.0)] * len(priced)),
        suggested=_simulate(worth, priced, held.plan),
    )


def _row(value: Compared | None) -> str:
    """Hundredths of the currency and whole Wh; empty for a day not compared."""
    if value is None:
        return ""
    worths = (value.actual, value.alone, value.suggested)
    parts = [round(o.worth * 100) for o in worths]
    for outcome in (value.alone, value.suggested):
        assert outcome.imported is not None and outcome.exported is not None
        parts += [round(outcome.imported), round(outcome.exported)]
    return ",".join(map(str, parts))


def _decode(row: str) -> Compared | None:
    """Read one row; ValueError when it is damaged. More places are left alone."""
    if not row:
        return None
    values = [int(part) for part in row.split(",")]
    actual, alone, suggested, alone_in, alone_out, in_, out = values[:7]
    return Compared(
        Outcome(actual / 100),
        Outcome(alone / 100, alone_in, alone_out),
        Outcome(suggested / 100, in_, out),
    )


def _held_of(data: object) -> Held | None:
    """Read a waiting day; an error when it is damaged."""
    if data is None:
        return None
    assert isinstance(data, Mapping)
    capacity, reserve, charging, discharging = map(float, data["battery"])
    return Held(
        str(data["of"]),
        capacity,
        reserve,
        charging,
        discharging,
        tuple(_CODES[code] for code in data["plan"]),
    )


def _is_day(day: object) -> bool:
    try:
        return date.fromisoformat(day).isoformat() == day  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


class Comparisons:
    """The days waiting to be compared, and those that were looked at."""

    def __init__(
        self,
        held: Mapping[str, Held | None] | None = None,
        rows: Mapping[str, str] | None = None,
    ) -> None:
        self._held = dict(held or {})
        self._rows = dict(rows or {})

    def __bool__(self) -> bool:
        """Whether any day was ever watched."""
        return bool(self._held or self._rows)

    def __contains__(self, day: str) -> bool:
        """Whether the day is settled."""
        return day in self._rows

    def __iter__(self):
        """The settled days."""
        return iter(sorted(self._rows))

    def day(self, day: str) -> Compared | None:
        """None for a day that was not compared."""
        return _decode(self._rows.get(day, ""))

    def waiting(self) -> list[str]:
        return sorted(self._held)

    def held(self, day: str) -> Held | None:
        return self._held.get(day)

    def hold(self, day: str, held: Held | None) -> bool:
        """Watch a day, with its suggestion once there is one; the first stays.

        Returns whether that changed anything.
        """
        if day in self._rows or self._held.get(day) is not None:
            return False
        if held is None and day in self._held:
            return False
        self._held[day] = held
        self._held = {d: self._held[d] for d in sorted(self._held)[-_WAITING:]}
        return True

    def settle(self, day: str, value: Compared | None, today: str) -> None:
        """Keep what came of a day and let go of those that are too old."""
        self._held.pop(day, None)
        self._rows[day] = _row(value)
        oldest = date(date.fromisoformat(today).year - 2, 1, 1).isoformat()
        kept = sorted(d for d in self._rows if d >= oldest)[-KEEP:]
        self._rows = {d: self._rows[d] for d in kept}

    def copy(self) -> Comparisons:
        """The same days, for another thread."""
        return Comparisons(self._held, self._rows)

    def as_dict(self) -> dict[str, dict]:
        """Return a JSON-ready copy."""
        waiting = {
            day: None
            if held is None
            else {
                "of": held.rests_on,
                "battery": [
                    held.capacity,
                    held.reserve,
                    held.charging,
                    held.discharging,
                ],
                "plan": "".join(_LETTERS[action] for action in held.plan),
            }
            for day, held in self._held.items()
        }
        return {"waiting": waiting, "days": dict(self._rows)}

    @classmethod
    def from_dict(cls, data: object) -> tuple[Comparisons, int]:
        """Read what ``as_dict`` wrote, and count the damaged days left out."""
        if data is None:
            return cls(), 0
        try:
            waiting, days = dict(data["waiting"]), dict(data["days"])  # type: ignore[index]
        except (KeyError, TypeError, ValueError):
            return cls(), 1
        held: dict[str, Held | None] = {}
        rows: dict[str, str] = {}
        damaged = 0
        for day, given in waiting.items():
            try:
                assert _is_day(day)
                held[day] = _held_of(given)
            except (AssertionError, KeyError, TypeError, ValueError):
                damaged += 1
        for day, row in days.items():
            try:
                assert _is_day(day)
                _decode(row)
                rows[day] = row
            except (AssertionError, AttributeError, TypeError, ValueError):
                damaged += 1
        return cls(held, rows), damaged
