"""Synthetic stock histories for tests and demos (S2-10). Never an input to a real decision.

`simulate` plays one item day by day: receipts arrive in the morning, customers buy during the day,
stock is read at the end of the day, and then a replenishment order may be placed. So the output is
consistent by construction: opening stock plus receipts minus sales is the stock on hand, and a day
without stock has no sales however large the demand was. The true demand is returned too, which real
data never has, so a forecast can be compared with what customers wanted.

Three demand archetypes:

* STEADY: demand nearly every day around a constant mean, with a weekday pattern.
* INTERMITTENT: most days without demand, then a few units at once.
* SEASONAL: as STEADY, with a yearly wave that peaks on `peak_day_of_year`.

Injected stockouts: a replenishment order is held back until the item has been out of stock for a
planned number of days (at least MIN_STOCKOUT_DAYS, so at least one whole week is affected). The
delay shows in the purchase as a long lead time, as a late supplier would.

Same `seed`, spec and dates, same output. Only `random.Random.random()` is used, because its
sequence for a seed is the one that Python guarantees to keep between versions.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

MIN_DAYS = 728  # two yearly cycles; also what the injected stockouts need to fit
MIN_STOCKOUT_DAYS = 14
MAX_STOCKOUT_DAYS = 28

_MILLI = 1000  # quantities are simulated as whole thousandths, so they are exact
_WEEKDAY = (0.9, 0.9, 0.95, 1.0, 1.2, 1.35, 0.7)  # Monday first; the mean is 1
_SEASON_AMPLITUDE = 0.7
_MAX_DELAY_DAYS = 2  # of an ordinary delivery


class Archetype(StrEnum):
    STEADY = "steady"
    INTERMITTENT = "intermittent"
    SEASONAL = "seasonal"


@dataclass(frozen=True)
class SeriesSpec:
    archetype: Archetype
    daily_mean: float  # stock units per day, averaged over a year
    lead_time_days: int
    moq: Decimal
    pack_size: Decimal
    fractional: bool = False  # sold by weight or volume: quantities have 3 decimals
    peak_day_of_year: int = 1  # SEASONAL only
    inject_stockouts: bool = False

    def __post_init__(self) -> None:
        if not (math.isfinite(self.daily_mean) and 0 < self.daily_mean <= 500):
            raise ValueError("daily_mean must be above 0 and at most 500")
        if self.lead_time_days < 1:
            raise ValueError("lead_time_days must be at least 1")
        if not 1 <= self.peak_day_of_year <= 366:
            raise ValueError("peak_day_of_year must be between 1 and 366")
        for name, value in (("moq", self.moq), ("pack_size", self.pack_size)):
            if value <= 0 or value * _MILLI % 1:
                raise ValueError(f"{name} must be above 0 with at most 3 decimals")


@dataclass(frozen=True)
class SyntheticPurchase:
    ordered: date
    received: date | None  # None: still on its way at the end of the history
    quantity: Decimal


@dataclass(frozen=True)
class SyntheticHistory:
    """One value per day from `start`, plus the purchases in the order they were placed."""

    start: date
    demand: tuple[Decimal, ...]  # what customers wanted
    sales: tuple[Decimal, ...]  # what was sold: never more than the stock
    on_hand: tuple[Decimal, ...]  # at the end of the day
    purchases: tuple[SyntheticPurchase, ...]

    def day(self, index: int) -> date:
        return self.start + timedelta(days=index)

    def stockouts(self) -> tuple[tuple[date, date], ...]:
        """First and last day (inclusive) of every run of days that ended without stock."""
        runs: list[tuple[date, date]] = []
        first: int | None = None
        for index, level in enumerate((*self.on_hand, Decimal(1))):
            if level == 0:
                first = index if first is None else first
            elif first is not None:
                runs.append((self.day(first), self.day(index - 1)))
                first = None
        return tuple(runs)


def _poisson(rng: random.Random, mean: float) -> int:
    """Knuth's method; the means used here are far below where exp(-mean) underflows."""
    limit, product, count = math.exp(-mean), rng.random(), 0
    while product > limit:
        product *= rng.random()
        count += 1
    return count


def _between(rng: random.Random, low: int, high: int) -> int:
    """A whole number from low to high, both included."""
    return low + int(rng.random() * (high - low + 1))


def _expected(spec: SeriesSpec, day: date) -> float:
    """Mean demand of a day, without the weekday pattern."""
    if spec.archetype is not Archetype.SEASONAL:
        return spec.daily_mean
    angle = 2 * math.pi * (day.timetuple().tm_yday - spec.peak_day_of_year) / 365.25
    return spec.daily_mean * (1 + _SEASON_AMPLITUDE * math.cos(angle))


def _demand(rng: random.Random, spec: SeriesSpec, day: date, burst: int) -> int:
    """Thousandths of a stock unit wanted on a day."""
    if spec.archetype is Archetype.INTERMITTENT:
        # A purchase of 1 to 2 * burst - 1 units, `burst` on average.
        wanted = rng.random() < spec.daily_mean / burst
        units = _between(rng, 1, 2 * burst - 1) if wanted else 0
    else:
        units = _poisson(rng, _expected(spec, day) * _WEEKDAY[day.weekday()])
    if not spec.fractional:
        return units * _MILLI
    return round(units * _MILLI * (0.85 + 0.3 * rng.random()))


def _stockout_days(rng: random.Random, days: int) -> list[int]:
    """The days from which the next order is held back, latest first."""
    windows = ((0.60, 0.70), (0.25, 0.40))
    return [int(days * (low + (high - low) * rng.random())) for low, high in windows]


@dataclass
class _Order:
    placed: int
    quantity: int
    arrives: int | None  # None: held back until the stock has run out


def simulate(spec: SeriesSpec, *, start: date, days: int, seed: str) -> SyntheticHistory:
    """The history of one item over `days` days from `start`."""
    if days < MIN_DAYS:
        raise ValueError(f"days must be at least {MIN_DAYS}")
    rng = random.Random(seed)  # noqa: S311 (demo data, not a secret)
    burst = max(2, math.ceil(spec.daily_mean * 8))  # units per purchase of an INTERMITTENT item
    pack, moq = int(spec.pack_size * _MILLI), int(spec.moq * _MILLI)
    planned = _stockout_days(rng, days) if spec.inject_stockouts else []
    injected = 0

    def need(day: date, cover_days: int) -> int:
        """Stock for the days ahead, with a margin that makes an unplanned stockout rare."""
        ahead = max(_expected(spec, day), _expected(spec, day + timedelta(days=cover_days)))
        units = ahead * cover_days * 1.2 + 3 * math.sqrt(ahead * cover_days)
        if spec.archetype is Archetype.INTERMITTENT:
            units += 2 * burst
        return math.ceil(units) * _MILLI

    reorder_cover = spec.lead_time_days + _MAX_DELAY_DAYS + 1
    level = need(start, reorder_cover + _between(rng, 5, 20))
    demand: list[int] = []
    sales: list[int] = []
    on_hand: list[int] = []
    orders: list[_Order] = []
    open_order: _Order | None = None
    for index in range(days):
        today = start + timedelta(days=index)
        if open_order is not None and open_order.arrives == index:
            level += open_order.quantity
            open_order = None
        wanted = _demand(rng, spec, today, burst)
        sold = min(wanted, level)
        level -= sold
        demand.append(wanted)
        sales.append(sold)
        on_hand.append(level)
        if open_order is not None and open_order.arrives is None and level == 0:
            length = _between(rng, MIN_STOCKOUT_DAYS, MAX_STOCKOUT_DAYS)
            open_order.arrives = max(index + length, open_order.placed + spec.lead_time_days)
            injected += open_order.arrives < days
        if open_order is None and level <= need(today, reorder_cover):
            target = need(today, reorder_cover + 21) + need(today, reorder_cover) - level
            packs = math.ceil(max(target, moq) / pack)
            hold = bool(planned) and index >= planned[-1]
            if hold:
                planned.pop()
            late = _between(rng, 0, _MAX_DELAY_DAYS)
            arrives = None if hold else index + spec.lead_time_days + late
            open_order = _Order(index, packs * pack, arrives)
            orders.append(open_order)
    if spec.inject_stockouts and not injected:
        raise RuntimeError(f"seed {seed!r}: the planned stockout does not fit in {days} days")

    def exact(values: list[int]) -> tuple[Decimal, ...]:
        return tuple(Decimal(value) / _MILLI for value in values)

    return SyntheticHistory(
        start=start,
        demand=exact(demand),
        sales=exact(sales),
        on_hand=exact(on_hand),
        purchases=tuple(
            SyntheticPurchase(
                ordered=start + timedelta(days=order.placed),
                received=start + timedelta(days=order.arrives)
                if order.arrives is not None and order.arrives < days
                else None,
                quantity=Decimal(order.quantity) / _MILLI,
            )
            for order in orders
        ),
    )
