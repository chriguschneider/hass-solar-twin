"""When keeping, selling or charging the battery is worth more (ADR-0016).

The plan to beat is the one of ``reserve.py``: the battery runs by itself. By
dynamic programming over the charge, hour by hour, a plan with at most two
stretches of doing something else is looked for, and it is only suggested when,
calculated once more exactly, it is clearly worth more. It switches nothing.

What a plan is worth is what ``money.py`` says the grid earned less what it cost,
less what storing loses, plus what the charge left at the end saves later.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import inf

from .balance import Flow
from .money import money
from .reserve import Battery, Coming

# Share of the stored energy that does not come out again: two conversions of
# about 95 % each, what home batteries reach as a round trip. A choice on the
# cautious side, not measured (docs/validation.md).
LOSS = 0.10
# Worth saying: this much of the currency and this share more than by itself.
WORTH = 0.20
WORTH_SHARE = 0.05
# A suggestion somebody can follow by hand.
MOST_STRETCHES = 2

SELF, KEEP, SELL, CHARGE = "self", "keep", "sell", "charge"
_MODES = (SELF, KEEP, SELL, CHARGE)
# Selling and charging at these shares of the greatest power.
SHARES = (0.25, 0.5, 0.75, 1.0)
_ACTIONS: tuple[tuple[str, float], ...] = (
    (SELF, 0.0),
    (KEEP, 0.0),
    *((SELL, share) for share in SHARES),
    *((CHARGE, share) for share in SHARES),
)
# Steps of the charge. Finer changes nothing that can be followed by hand.
_LEVELS = 48
# An hour at an end of a stretch that moves less is no part of it, in Wh, and a
# stretch that brings less than this is left out.
_LEAST_WH = 50.0
_LEAST_GAIN = 0.05
_TINY = 1e-9
# Less than this differently is doing the same, in Wh.
_SAME = 1.0
_HOUR = timedelta(hours=1)

Action = tuple[str, float]


@dataclass(frozen=True, slots=True)
class Priced:
    """An hour to come, or what is left of one, and its prices per kWh."""

    coming: Coming
    buy: float
    sell: float


@dataclass(frozen=True, slots=True)
class Moved:
    """What an hour does, in Wh: the battery takes in ``battery`` or gives it."""

    charge: float
    battery: float
    imported: float
    exported: float


@dataclass(frozen=True, slots=True)
class Stretch:
    """Whole hours of doing the same, and how much energy that is about in Wh."""

    action: str
    start: datetime
    end: datetime
    energy: float


@dataclass(frozen=True, slots=True)
class Suggestion:
    """What to do, what it brings, and the plan by the hour it was counted with."""

    stretches: tuple[Stretch, ...]
    gain: float
    plan: tuple[Action, ...]


def _moved(
    battery: Battery,
    over: float,
    length: float,
    charge: float,
    mode: str,
    share: float,
) -> float:
    """What the battery takes in (more than 0) or gives, with ``over`` from the sun."""
    # Written out: this runs some ten thousand times for one suggestion.
    if over >= 0:
        room = battery.capacity - charge
        most = battery.charging * length
        stored = over if over < most else most
        if room < stored:
            stored = room
        if stored < 0:
            stored = 0.0
        given = 0.0
    else:
        stored = 0.0
        usable = charge - battery.reserve
        most = battery.discharging * length
        given = -over if -over < most else most
        if usable < given:
            given = usable
        if given < 0:
            given = 0.0
    if mode == KEEP:
        return stored
    if mode == CHARGE:
        wanted = min(share * battery.charging * length, battery.capacity - charge)
        return max(wanted, stored)
    # Not while the sun has power over: "selling from the battery" would mostly
    # be not storing the sun, which is something else to do.
    if mode == SELL and over <= 0:
        wanted = min(share * battery.discharging * length, charge - battery.reserve)
        return -max(wanted, given)
    return stored - given


def act(battery: Battery, coming: Coming, charge: float, action: Action) -> Moved:
    """One hour from a charge; ``self`` is exactly what ``reserve.outlook`` does."""
    assert coming.sun is not None and coming.house is not None
    length = (coming.end - coming.start) / _HOUR
    over = coming.sun - coming.house
    moved = _moved(battery, over, length, charge, *action)
    rest = over - moved
    return Moved(charge + moved, moved, max(-rest, 0.0), max(rest, 0.0))


class Worth:
    """What the hours and the charge left are worth."""

    def __init__(self, battery: Battery, hours: Sequence[Priced]) -> None:
        self.battery = battery
        self.hours = hours
        # What storing loses is taken at the dearest it could have been used at,
        # so that a loss is never counted too low.
        self.lost = max(0.0, *(max(h.buy, h.sell) for h in hours)) * LOSS
        # What is left saves the lowest buying price later. A price of nothing or
        # less would make emptying the battery free just because the hours end.
        bought = [h.buy for h in hours if h.buy > 0]
        self.left = min(bought, default=0.0) * (1 - LOSS)

    def money(self, hour: Priced, moved: Moved) -> float:
        """Earned less paid, as ``money.py`` counts it."""
        flow = Flow(
            house=hour.coming.house,
            imported=moved.imported,
            exported=moved.exported,
        )
        value = money(flow, hour.buy, hour.sell)
        assert value.earned is not None and value.cost is not None
        return value.earned - value.cost

    def hour(self, hour: Priced, moved: Moved, alone: float) -> float:
        """With the losses; ``alone`` is what the battery does by itself here."""
        return self.money(hour, moved) - self.losses(hour, moved.battery, alone) / 1000

    def losses(self, hour: Priced, moved: float, alone: float) -> float:
        """Of storing, and of what is sold out of the store beyond by itself.

        What is left at the end is counted after losses, so a sale has to be too:
        otherwise equal prices would already make selling look worth it.
        """
        lost = moved * self.lost if moved > 0 else 0.0
        if moved < 0 and hour.sell > 0:
            lost += max(alone - moved, 0.0) * hour.sell * LOSS
        return lost

    def plain(self, hour: Priced, rest: float, moved: float, alone: float) -> float:
        """``hour`` without building a ``Flow``, for the search."""
        grid = rest * (hour.sell if rest > 0 else hour.buy)
        return (grid - self.losses(hour, moved, alone)) / 1000

    def end(self, charge: float) -> float:
        return max(charge - self.battery.reserve, 0.0) / 1000 * self.left

    def of(self, plan: Sequence[Action]) -> tuple[float, list[float]]:
        """The worth of a plan, and per hour the energy it moves differently."""
        charge, value = self.battery.charge, 0.0
        amounts = []
        for hour, action in zip(self.hours, plan, strict=True):
            moved = act(self.battery, hour.coming, charge, action)
            alone = act(self.battery, hour.coming, charge, (SELF, 0.0))
            amounts.append(_amount(action[0], moved.battery, alone.battery))
            value += self.hour(hour, moved, alone.battery)
            charge = moved.charge
        return value + self.end(charge), amounts


def _amount(mode: str, moved: float, alone: float) -> float:
    """What is kept, sold from the battery or bought for it, beyond by itself."""
    if mode == KEEP:
        return max(-alone, 0.0)
    if mode == SELL:
        return max(-moved, 0.0) - max(-alone, 0.0)
    if mode == CHARGE:
        return moved - max(alone, 0.0)
    return 0.0


def _search(worth: Worth) -> list[list[Action]]:
    """The best plans with at most ``MOST_STRETCHES``, over steps of the charge.

    One without charging from the grid and one without selling: no plan has both.
    What the hours do is worked out once for the two.
    """
    battery, hours = worth.battery, worth.hours
    low = min(battery.reserve, battery.charge, battery.capacity)
    high = max(battery.capacity, battery.charge)
    step = (high - low) / _LEVELS
    levels = [low + step * n for n in range(_LEVELS + 1)]

    def place(charge: float) -> tuple[int, float]:
        at = (charge - low) / step
        n = min(max(int(at), 0), _LEVELS - 1)
        return n, min(max(at - n, 0.0), 1.0)

    # For every hour, per charge and mode: (worth of this hour, place after it).
    every: list[list[list[list[tuple[float, int, float]]]]] = []
    # Charging for the house alone has to beat the losses. With one buying price
    # it never does, and one search is enough.
    bought = [h.buy for h in hours]
    charging = max(bought) > min(bought) + worth.lost
    actions = [a for a in _ACTIONS if charging or a[0] != CHARGE]
    for hour in hours:
        coming = hour.coming
        assert coming.sun is not None and coming.house is not None
        length = (coming.end - coming.start) / _HOUR
        over = coming.sun - coming.house
        moves: list[list[list[tuple[float, int, float]]]] = []
        # With sun over, selling is the same as by itself.
        possible = [(m, s) for m, s in actions if over <= 0 or m != SELL]
        for charge in levels:
            alone = _moved(battery, over, length, charge, SELF, 0.0)
            given: list[list[tuple[float, int, float]]] = [[] for _ in _MODES]
            for mode, share in possible:
                moved = _moved(battery, over, length, charge, mode, share)
                # An hour that does nothing else is no part of a stretch.
                if mode != SELF and abs(moved - alone) < _SAME:
                    continue
                reward = worth.plain(hour, over - moved, moved, alone)
                given[_MODES.index(mode)].append((reward, *place(charge + moved)))
            moves.append(given)
        every.append(moves)
    return [
        _best(worth, every, levels, place, without)
        for without in ((CHARGE, SELL) if charging else (CHARGE,))
    ]


def _best(
    worth: Worth,
    every: list[list[list[list[tuple[float, int, float]]]]],
    levels: list[float],
    place: Callable[[float], tuple[int, float]],
    without: str,
) -> list[Action]:
    """The best plan that never does ``without``."""
    battery, hours = worth.battery, worth.hours
    modes = [n for n, mode in enumerate(_MODES) if mode != without]
    states = [(u, m) for u in range(MOST_STRETCHES + 1) for m in modes]
    # ahead[t][used, mode before]: the worth from hour t on, by charge.
    ahead: list[dict[tuple[int, int], list[float]]] = [
        {} for _ in range(len(hours) + 1)
    ]
    ahead[-1] = dict.fromkeys(states, [worth.end(charge) for charge in levels])
    for t in range(len(hours) - 1, -1, -1):
        after, moves = ahead[t + 1], every[t]
        # The best of every mode, by how many stretches are used after it.
        best: dict[tuple[int, int], list[float]] = {}
        for used, mode in states:
            if mode and not used:
                continue
            values = after[used, mode]
            found = best[used, mode] = []
            # Written out like ``_moved``: the most of the time goes here.
            for given in moves:
                most = -inf
                for reward, n, part in given[mode]:
                    low = values[n]
                    value = reward + low + (values[n + 1] - low) * part
                    if value > most:
                        most = value
                found.append(most)
        for used, before in states:
            # Nothing was done before the first stretch.
            since = before if used else 0
            choices = [
                best[then, mode]
                for mode in modes
                if (then := used + (mode not in (0, since))) <= MOST_STRETCHES
            ]
            ahead[t][used, before] = [max(v) for v in zip(*choices, strict=True)]

    def between(values: list[float], n: int, part: float) -> float:
        return values[n] + (values[n + 1] - values[n]) * part

    plan: list[Action] = []
    charge, used, before = battery.charge, 0, 0
    for t, hour in enumerate(hours):
        chosen = None
        alone = act(battery, hour.coming, charge, (SELF, 0.0)).battery
        # By itself comes first, so it wins every tie.
        for action in _ACTIONS:
            if action[0] == without:
                continue
            mode = _MODES.index(action[0])
            then = used + (mode not in (0, before))
            if then > MOST_STRETCHES:
                continue
            moved = act(battery, hour.coming, charge, action)
            if mode and abs(moved.battery - alone) < _SAME:
                continue
            value = worth.hour(hour, moved, alone) + between(
                ahead[t + 1][then, mode], *place(moved.charge)
            )
            if chosen is None or value > chosen[0] + _TINY:
                chosen = value, action, moved.charge, then, mode
        assert chosen is not None
        _, action, charge, used, before = chosen
        plan.append(action)
    return plan


def _stretches(plan: Sequence[Action]) -> list[range]:
    """The hours of each stretch."""
    found: list[range] = []
    start = 0
    for n in range(1, len(plan) + 1):
        if n == len(plan) or plan[n][0] != plan[start][0]:
            if plan[start][0] != SELF:
                found.append(range(start, n))
            start = n
    return found


def _tidy(worth: Worth, plan: list[Action]) -> list[Action]:
    """Take out what changes nothing or brings next to nothing."""
    changed = True
    while changed:
        changed = False
        value, amounts = worth.of(plan)
        for hours in _stretches(plan):
            ends = [n for n in (hours[0], hours[-1]) if amounts[n] < _LEAST_WH]
            if ends:
                plan[ends[0]] = (SELF, 0.0)
                changed = True
                break
            without = list(plan)
            for n in hours:
                without[n] = (SELF, 0.0)
            if worth.of(without)[0] > value - _LEAST_GAIN:
                plan = without
                changed = True
                break
    return plan


def _whole(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def suggest(battery: Battery, hours: Sequence[Priced]) -> Suggestion | None:
    """What is worth doing in these hours, None when by itself is as good."""
    if not hours or battery.capacity <= min(battery.reserve, battery.charge):
        return None
    worth = Worth(battery, hours)
    nothing = [(SELF, 0.0)] * len(hours)
    alone = worth.of(nothing)[0]
    # Never both: a contract to feed in often pays for the own sun only, so
    # nothing bought from the grid may be meant to be sold. Tidying only takes
    # out, so this stays so.
    plan = max(
        (_tidy(worth, found) for found in _search(worth)),
        key=lambda found: worth.of(found)[0],
    )
    value, amounts = worth.of(plan)
    gain = value - alone
    # The share is of what by itself is worth without what storing loses.
    charge, base = battery.charge, 0.0
    for hour in hours:
        moved = act(battery, hour.coming, charge, (SELF, 0.0))
        base += worth.money(hour, moved)
        charge = moved.charge
    base += worth.end(charge)
    if gain < max(WORTH, WORTH_SHARE * abs(base)):
        return None
    stretches = tuple(
        Stretch(
            action=plan[r[0]][0],
            start=_whole(hours[r[0]].coming.start),
            end=hours[r[-1]].coming.end,
            energy=sum(amounts[n] for n in r),
        )
        for r in _stretches(plan)
    )
    return Suggestion(stretches, gain, tuple(plan))
