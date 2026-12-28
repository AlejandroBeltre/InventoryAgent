"""The reorder policy: from a forecast to an order quantity (FR-D1).

Pure Python, no Django and no model: the same inputs always give the same plan. It proposes a
quantity for one item from one supplier and decides nothing else; the risk checks and a human
approval come after it.

The rule
--------
    reorder point = demand over lead time plus review period, at the service level
    position      = stock on hand + stock on order
    shortage      = reorder point - position
    quantity      = 0 if there is no shortage, else the fewest whole packs that cover both the
                    shortage and the minimum order quantity

The next chance to order comes one review period later, and that order arrives one lead time after
it, so the stock has to last for both. That is why the reorder point is also the level that the
order fills up to. The horizon is counted in whole weeks, and a started week counts
(`PlanningHorizon.weeks`).

When the latest sales are missing
---------------------------------
A forecast can start before the data cutoff, because the client has not imported the sales of the
last weeks. It then covers those weeks first and the horizon after them. What was sold in them has
left the shelf, unless the stock is newer. So the demand also counts each of these weeks that was
not over on `stock_date`, the last day whose sales and deliveries are in the stock on hand. The
reorder point includes them. Stock that is older than the start of the forecast gives no plan: the
sales between the two are in neither number.

Demand over the whole horizon
-----------------------------
The forecast gives quantiles per week. Adding up the weekly high quantiles is wrong: it assumes that
every week is a bad one at the same time, and buys too much. So the total is put together from its
mean and its spread:

* The mean of a week comes from its three quantiles, as the three-point distribution that has the
  mean and variance of a normal one when the quantiles are those of a normal one. For 10%, 50% and
  90% the weights are about 0.3, 0.4 and 0.3. The median alone would be too low for demand that
  is often zero and sometimes large.
* The spread of a week is the distance from the median to the high quantile, in standard
  deviations.
* How far the weeks move together is read from how the spread grows along the horizon. A constant
  spread means that each week misses on its own, and the squares are added. A growing spread means
  that what is missed in one week stays in the weeks after it. With `s1, s2, ...` the spreads,
  `c1 = s1` and `ck = sqrt(sk^2 - s(k-1)^2)` (0 where the spread does not grow), the variance of the
  total is the sum of the squares of `c1`, `c1 + c2`, `c1 + c2 + c3` and so on. This is exact for
  the naive method and for exponential smoothing without a trend, where a miss stays in full or in
  one fixed part. Weeks that the stock already contains are not in the total, but a miss that
  started in them still counts in the weeks after.
* The total at the service level is the mean plus the spread times the normal value of that level.

Known limits
------------
Coverage was measured on synthetic demand with a service level of 95% and 2, 4 and 8 weeks.

* The total is taken as normal, which demand with many weeks without sales is not. Regular demand
  was covered 91% to 98% of the time with `auto_ets`, and demand in one week of five 88% to 95%
  with `tsb` and `adida`. The naive method
  buys more than needed where demand only varies around a fixed level.
* An item that sells in fewer weeks than the high quantile can see (at 90%, fewer than about one in
  ten) is covered far less, 63% to 91%. Its forecast is often zero, and then so is its reorder
  point. The reason NO_DEMAND_EXPECTED tells this from an item that has enough stock. A better
  answer needs models that forecast the total itself.
* If the history ends in stockout weeks, the first spread already holds several weeks of change,
  and the weeks look less connected than they are.

Status (rule 3: loud failure)
-----------------------------
Every plan has a reason, which gives its status. Without a usable forecast, or without a known
stock, there are no numbers at all: None, never zero. Values that cannot be right, such as a
negative stock, raise ValueError.

All quantities are decimals with at most 3 places. Only the normal values start as floats, and they
are rounded to 9 places before use, so that no processor can change a result.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal, localcontext
from enum import StrEnum
from statistics import NormalDist

from engine.forecasting import ForecastResult, ForecastStatus, PeriodForecast, QuantileLevels
from engine.weekly import PlanningHorizon, week_start

# Stored with every plan. Change it with every change that can alter a number; never reuse one.
FORMULA_VERSION = "reorder-1"

_ZERO = Decimal(0)
_QUANTUM = Decimal("0.001")
_PRECISION = 50


class PolicyStatus(StrEnum):
    ORDER = "ORDER"
    NO_ORDER = "NO_ORDER"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    FAILED = "FAILED"


class PolicyReason(StrEnum):
    BELOW_REORDER_POINT = "BELOW_REORDER_POINT"
    ENOUGH_STOCK = "ENOUGH_STOCK"
    NO_DEMAND_EXPECTED = "NO_DEMAND_EXPECTED"  # the reorder point is zero
    NO_FORECAST = "NO_FORECAST"  # the item has none, or its data was not enough for the model
    FORECAST_TOO_SHORT = "FORECAST_TOO_SHORT"  # fewer weeks than lead time plus review period
    STOCK_UNKNOWN = "STOCK_UNKNOWN"
    STOCK_OUTDATED = "STOCK_OUTDATED"  # older than the start of the forecast
    FORECAST_FAILED = "FORECAST_FAILED"


_STATUS = {
    PolicyReason.BELOW_REORDER_POINT: PolicyStatus.ORDER,
    PolicyReason.ENOUGH_STOCK: PolicyStatus.NO_ORDER,
    PolicyReason.NO_DEMAND_EXPECTED: PolicyStatus.NO_ORDER,
    PolicyReason.NO_FORECAST: PolicyStatus.INSUFFICIENT_DATA,
    PolicyReason.FORECAST_TOO_SHORT: PolicyStatus.INSUFFICIENT_DATA,
    PolicyReason.STOCK_UNKNOWN: PolicyStatus.INSUFFICIENT_DATA,
    PolicyReason.STOCK_OUTDATED: PolicyStatus.INSUFFICIENT_DATA,
    PolicyReason.FORECAST_FAILED: PolicyStatus.FAILED,
}


def _check_quantity(name: str, value: Decimal, *, above_zero: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if value < 0 or (above_zero and value == 0):
        raise ValueError(f"{name} must {'be above zero' if above_zero else 'not be negative'}")
    with localcontext(prec=_PRECISION):
        if value % _QUANTUM:
            raise ValueError(f"{name} must have at most 3 decimals")


@dataclass(frozen=True)
class ReorderInputs:
    """Everything besides the forecast that decides the order. Quantities are in stock units."""

    horizon: PlanningHorizon  # with the lead time of the supplier that would get the order
    service_level: Decimal  # at least 0.5 and below 1
    moq: Decimal
    pack_size: Decimal  # stock units per pack
    on_hand: Decimal | None  # None: not known
    stock_date: date | None  # the last day whose sales and deliveries are in on_hand
    on_order: Decimal  # ordered and not received yet

    def __post_init__(self) -> None:
        level = self.service_level
        if (
            not isinstance(level, Decimal)
            or not level.is_finite()
            or not Decimal("0.5") <= level < 1
        ):
            raise ValueError("service_level must be a Decimal of at least 0.5 and below 1")
        _check_quantity("moq", self.moq, above_zero=True)
        _check_quantity("pack_size", self.pack_size, above_zero=True)
        _check_quantity("on_order", self.on_order)
        if (self.on_hand is None) != (self.stock_date is None):
            raise ValueError("on_hand and stock_date must be given together")
        if self.on_hand is not None:
            _check_quantity("on_hand", self.on_hand)


@dataclass(frozen=True)
class DemandTotal:
    """Demand over several weeks. `at_level` is rounded up, so that it never covers less."""

    expected: Decimal
    at_level: Decimal

    @property
    def safety_stock(self) -> Decimal:
        return self.at_level - self.expected


@dataclass(frozen=True)
class OrderNumbers:
    demand: DemandTotal
    demand_from: date  # the Monday of the first week in `demand`
    position: Decimal
    shortage: Decimal  # zero if there is none
    packs: int
    quantity: Decimal  # packs * pack_size

    @property
    def reorder_point(self) -> Decimal:
        """Also the level that the order fills up to."""
        return self.demand.at_level


@dataclass(frozen=True)
class OrderPlan:
    """The outcome for one item. `numbers` is None unless the status is ORDER or NO_ORDER."""

    reason: PolicyReason
    inputs: ReorderInputs
    numbers: OrderNumbers | None = None
    formula_version: str = FORMULA_VERSION

    @property
    def status(self) -> PolicyStatus:
        return _STATUS[self.reason]


def _normal_value(level: float) -> Decimal:
    """How many standard deviations above the mean this level of a normal distribution lies."""
    return Decimal(NormalDist().inv_cdf(level)).quantize(Decimal("1e-9"))


def demand_total(
    periods: Sequence[PeriodForecast],
    levels: QuantileLevels,
    service_level: Decimal,
    *,
    skip: int = 0,
) -> DemandTotal:
    """The demand of these weeks together, without the first `skip`; see the module docstring.

    `periods` starts with the first week of the forecast, also when that week is skipped: the
    spread of the later ones includes what was missed in it.

    `levels` are those of the forecast. They must lie far enough from the median to say something
    about the mean (their normal values multiplied give at least 1); the default 10% and 90% do.
    """
    if not 0 <= skip < len(periods):
        raise ValueError("there are no weeks to add up")
    with localcontext(prec=_PRECISION):
        below, above = -_normal_value(levels.low), _normal_value(levels.high)
        if below * above < 1:
            raise ValueError(f"the levels {levels.low} and {levels.high} are too near the median")
        low_weight = 1 / (below * (below + above))
        high_weight = 1 / (above * (below + above))
        mean = sum(
            (
                p.median + low_weight * (p.low - p.median) + high_weight * (p.high - p.median)
                for p in periods[skip:]
            ),
            _ZERO,
        )
        # carried[k]: what a miss of one week adds up to over that week and the k - 1 after it.
        largest = _ZERO
        carried = [_ZERO]
        for period in periods:
            spread = (period.high - period.median) / above
            carried.append(carried[-1] + max(_ZERO, spread**2 - largest**2).sqrt())
            largest = max(largest, spread)
        end = len(periods)
        variance = sum(
            ((carried[end - k] - carried[max(0, skip - k)]) ** 2 for k in range(end)), _ZERO
        )
        total = mean + _normal_value(float(service_level)) * variance.sqrt()
        return DemandTotal(
            expected=mean.quantize(_QUANTUM, ROUND_HALF_EVEN),
            at_level=total.quantize(_QUANTUM, ROUND_CEILING),
        )


def packs_to_order(shortage: Decimal, moq: Decimal, pack_size: Decimal) -> int:
    """The fewest whole packs that cover the shortage and the minimum order. 0 for no shortage."""
    if shortage <= 0:
        return 0
    with localcontext(prec=_PRECISION):
        packs, rest = divmod(max(shortage, moq), pack_size)
        return int(packs) + (rest > 0)


def plan_order(forecast: ForecastResult | None, inputs: ReorderInputs) -> OrderPlan:
    """What to order now for one item. `forecast` is None for an item whose tier allows none."""
    if forecast is None or forecast.status is ForecastStatus.INSUFFICIENT_DATA:
        return OrderPlan(PolicyReason.NO_FORECAST, inputs)
    if forecast.status is ForecastStatus.FAILED:
        return OrderPlan(PolicyReason.FORECAST_FAILED, inputs)
    # The horizon starts after the last complete week before the cutoff. Earlier weeks of the
    # forecast are those whose sales are missing. It can also be longer than the horizon, because
    # it covers the slowest supplier of the item.
    planning_start = week_start(forecast.data_cutoff + timedelta(days=1))
    missing = [p for p in forecast.periods if p.week_start < planning_start]
    end = len(missing) + inputs.horizon.weeks
    if len(forecast.periods) < end:
        return OrderPlan(PolicyReason.FORECAST_TOO_SHORT, inputs)
    if inputs.on_hand is None or inputs.stock_date is None:
        return OrderPlan(PolicyReason.STOCK_UNKNOWN, inputs)
    if inputs.stock_date < forecast.periods[0].week_start - timedelta(days=1):
        return OrderPlan(PolicyReason.STOCK_OUTDATED, inputs)

    # A week that was over on the stock date has left the stock already. One that was not counts
    # whole, which is the safe side.
    skip = sum(p.week_start + timedelta(days=6) <= inputs.stock_date for p in missing)
    demand = demand_total(forecast.periods[:end], forecast.levels, inputs.service_level, skip=skip)
    with localcontext(prec=_PRECISION):
        position = inputs.on_hand + inputs.on_order
        shortage = max(_ZERO, demand.at_level - position)
        packs = packs_to_order(shortage, inputs.moq, inputs.pack_size)
        numbers = OrderNumbers(
            demand=demand,
            demand_from=forecast.periods[skip].week_start,
            position=position,
            shortage=shortage,
            packs=packs,
            quantity=packs * inputs.pack_size,
        )
    if packs:
        reason = PolicyReason.BELOW_REORDER_POINT
    elif demand.at_level == 0:
        reason = PolicyReason.NO_DEMAND_EXPECTED
    else:
        reason = PolicyReason.ENOUGH_STOCK
    return OrderPlan(reason, inputs, numbers)
