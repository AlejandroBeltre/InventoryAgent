"""The calibration tier of an item: which items get a forecast, and how much is trusted (FR-C5).

Pure Python, no Django. The gate sits between the weekly series and the models. It reads one item at
one location and answers three questions: which tier, why, and what data would raise it. It returns
codes and numbers, never sentences, so the interface can say it in every language.

Tiers
-----
Each tier needs everything the one below needs. The numbers are the defaults of `TierConfig`.

* MANUAL (0): the item does not reach BASELINE. No forecast.
* BASELINE (1): usable history of at least 3 planning horizons, and 8 usable weeks with sales.
* CALIBRATED (2): 52 weeks of history, 52 weeks with a verified stock state, and 52 weeks (364 days)
  of purchase history, counted from the oldest order that has arrived.
* SEASONAL (3): 104 weeks of history.

Without a planning horizon (no supplier lead time is known) an item is MANUAL: nothing says how much
history it needs or how far ahead to look, and a made-up lead time would be a guess.

How history is measured
-----------------------
* Only up to the last sale or stock record. The series continues to the cutoff with weeks without
  sales, and an item must not climb a tier because nobody sends data.
* In whole weeks. A year is 52 weeks and two are 104, the cycles that a weekly model sees.
* A week is usable when its demand is known. Stockout weeks are not usable, so they do not count for
  the BASELINE minimum, even with some sales. They do count for the length in weeks, because a year
  with a stockout is still a year.
* A week has a verified stock state when it is OBSERVED or STOCKOUT (see `engine.weekly`). In the
  other weeks a zero may hide a stockout. An item without stock counts therefore stays at BASELINE,
  also when stockout periods were recorded: nothing says that the other weeks had stock.

What lowers a tier or needs attention
-------------------------------------
* Stale data: no sale and no stock record for more than `stale_after_days` days. The item moves one
  tier down, `demoted_from` keeps the tier it had and the status is STALE. A BASELINE item moves to
  MANUAL, so it gets no forecast until new data arrives.
* A stock history that contradicts itself: no week can be verified, so the item stays at BASELINE at
  most, with the status INCONSISTENT_STOCK. It still gets a forecast because correct records can
  cause this: the level carried between counts does not include receipts. Setting
  `forecast_inconsistent_stock` to False gives these items no forecast.

When several apply, `status` is the most serious one and `reasons` lists all of them.
Ask `can_forecast` before making a forecast; do not infer it from the status.

A forecast says nothing about stale data or contradicting stock. Store the tier, `status` and
`reasons` with it, or the warning is lost.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import IntEnum, StrEnum

from engine.stockouts import SeriesKey, Status
from engine.weekly import PlanningHorizon, SkuHistory, WeeklySeries, WeekState


class Tier(IntEnum):
    MANUAL = 0
    BASELINE = 1
    CALIBRATED = 2
    SEASONAL = 3


class TierStatus(StrEnum):
    """From the most to the least serious."""

    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    STALE = "STALE"
    INCONSISTENT_STOCK = "INCONSISTENT_STOCK"
    OK = "OK"


class TierReason(StrEnum):
    BELOW_MINIMUM = "BELOW_MINIMUM"
    MEETS_BASELINE = "MEETS_BASELINE"
    MEETS_CALIBRATED = "MEETS_CALIBRATED"
    MEETS_SEASONAL = "MEETS_SEASONAL"
    STALE_DATA = "STALE_DATA"
    INCONSISTENT_STOCK = "INCONSISTENT_STOCK"


class NeedCode(StrEnum):
    SUPPLIER_LEAD_TIME = "SUPPLIER_LEAD_TIME"  # no planning horizon without it
    USABLE_HISTORY_DAYS = "USABLE_HISTORY_DAYS"
    WEEKS_WITH_SALES = "WEEKS_WITH_SALES"
    HISTORY_WEEKS = "HISTORY_WEEKS"
    VERIFIED_STOCK_WEEKS = "VERIFIED_STOCK_WEEKS"
    PURCHASE_HISTORY_DAYS = "PURCHASE_HISTORY_DAYS"
    CONSISTENT_STOCK = "CONSISTENT_STOCK"  # correct the contradicting stock records
    RECENT_DATA = "RECENT_DATA"  # a new sale or stock record


@dataclass(frozen=True)
class Need:
    """Something the next tier asks for and the item does not have."""

    code: NeedCode
    have: int | None = None  # None when the need is not an amount
    required: int | None = None


@dataclass(frozen=True)
class PurchaseEntry:
    ordered: date
    received: date | None = None  # None: not received yet

    def __post_init__(self) -> None:
        if self.received is not None and self.received < self.ordered:
            raise ValueError(f"received ({self.received}) before it was ordered ({self.ordered})")


@dataclass(frozen=True)
class TierConfig:
    """Starting defaults, to be tuned per client."""

    min_horizons: int = 3
    min_weeks_with_sales: int = 8
    calibrated_weeks: int = 52
    seasonal_weeks: int = 104
    stale_after_days: int = 35
    forecast_inconsistent_stock: bool = True

    def __post_init__(self) -> None:
        for name in (
            "min_horizons",
            "min_weeks_with_sales",
            "calibrated_weeks",
            "seasonal_weeks",
            "stale_after_days",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a whole number of at least 1")
        if not isinstance(self.forecast_inconsistent_stock, bool):
            raise ValueError("forecast_inconsistent_stock must be True or False")
        if self.seasonal_weeks < self.calibrated_weeks:
            raise ValueError("seasonal_weeks must not be below calibrated_weeks")


@dataclass(frozen=True)
class TierResult:
    key: SeriesKey
    as_of: date
    tier: Tier
    status: TierStatus
    reasons: tuple[TierReason, ...]
    needs: tuple[Need, ...]  # what would raise the item one tier; empty at the top
    demoted_from: Tier | None = None  # set only when stale data lowered the tier
    last_data_date: date | None = None  # the last sale or stock record

    @property
    def can_forecast(self) -> bool:
        return self.tier >= Tier.BASELINE


DEFAULT_TIER_CONFIG = TierConfig()

_MEETS = {
    Tier.MANUAL: TierReason.BELOW_MINIMUM,
    Tier.BASELINE: TierReason.MEETS_BASELINE,
    Tier.CALIBRATED: TierReason.MEETS_CALIBRATED,
    Tier.SEASONAL: TierReason.MEETS_SEASONAL,
}


def _last_data_date(history: SkuHistory, as_of: date) -> date | None:
    """The last sale or stock record up to the cutoff. Purchases are neither."""
    stock = history.stock
    days = [s.date for s in history.sales]
    days += [c.as_of_date for c in stock.counts]
    days += [a.date for a in stock.adjustments]
    for period in stock.recorded_periods:
        days.append(period.start)
        if period.end is not None:
            days.append(period.end)
    return max((day for day in days if day <= as_of), default=None)


def _purchase_history_days(purchases: Sequence[PurchaseEntry], as_of: date) -> int:
    """Days from the oldest order that has arrived to the cutoff, both included."""
    ordered = [p.ordered for p in purchases if p.received is not None and p.received <= as_of]
    return (as_of - min(ordered)).days + 1 if ordered else 0


def _needs_by_tier(
    series: WeeklySeries,
    purchases: Sequence[PurchaseEntry],
    horizon: PlanningHorizon | None,
    last_data: date | None,
    config: TierConfig,
) -> dict[Tier, list[Need]]:
    """What the item lacks for each tier, not repeating what a lower tier already asks for."""
    weeks = [w for w in series.weeks if last_data is not None and w.week_start <= last_data]
    usable = [w.demand for w in weeks if w.demand is not None]
    verified = sum(w.state is not WeekState.UNVERIFIED for w in weeks)
    inconsistent = series.stock_status is Status.INCONSISTENT

    def lacking(*amounts: tuple[NeedCode, int, int]) -> list[Need]:
        return [Need(code, have, need) for code, have, need in amounts if have < need]

    history = (NeedCode.HISTORY_WEEKS, len(weeks))
    with_sales = (
        NeedCode.WEEKS_WITH_SALES,
        sum(d > 0 for d in usable),
        config.min_weeks_with_sales,
    )
    if horizon is None:
        baseline = [Need(NeedCode.SUPPLIER_LEAD_TIME), *lacking(with_sales)]
    else:
        days = (NeedCode.USABLE_HISTORY_DAYS, 7 * len(usable), config.min_horizons * horizon.days)
        baseline = lacking(days, with_sales)
    calibrated = lacking(
        (*history, config.calibrated_weeks),
        (
            NeedCode.PURCHASE_HISTORY_DAYS,
            _purchase_history_days(purchases, series.as_of),
            7 * config.calibrated_weeks,
        ),
    )
    if inconsistent:
        # How many weeks could be verified is unknown until the records are corrected.
        blocked = calibrated if config.forecast_inconsistent_stock else baseline
        blocked.append(Need(NeedCode.CONSISTENT_STOCK))
    else:
        calibrated += lacking((NeedCode.VERIFIED_STOCK_WEEKS, verified, config.calibrated_weeks))
    return {
        Tier.BASELINE: baseline,
        Tier.CALIBRATED: calibrated,
        Tier.SEASONAL: lacking((*history, config.seasonal_weeks)),
    }


def assign_tier(
    history: SkuHistory,
    series: WeeklySeries,
    *,
    purchases: Sequence[PurchaseEntry],
    horizon: PlanningHorizon | None,
    config: TierConfig = DEFAULT_TIER_CONFIG,
) -> TierResult:
    """The tier of one item at one location. See the module docstring for the rules.

    `series` is the weekly series built from `history`; its `as_of` is the cutoff.
    `horizon` is None when the item has no known lead time.
    """
    if history.key != series.key:
        raise ValueError(f"the history is of {history.key} and the series of {series.key}")
    as_of = series.as_of
    last_data = _last_data_date(history, as_of)
    needs = _needs_by_tier(series, purchases, horizon, last_data, config)

    earned = Tier.MANUAL
    for candidate, lacking in needs.items():
        if lacking:
            break
        earned = candidate

    stale = last_data is not None and (as_of - last_data).days > config.stale_after_days
    demoted = stale and earned > Tier.MANUAL
    tier = Tier(earned - 1) if demoted else earned
    inconsistent = series.stock_status is Status.INCONSISTENT

    reasons = [_MEETS[earned]]
    if stale:
        reasons.append(TierReason.STALE_DATA)
    if inconsistent:
        reasons.append(TierReason.INCONSISTENT_STOCK)

    # An item can be held at MANUAL only by the contradiction, with enough history.
    held_by_stock = needs[Tier.BASELINE] == [Need(NeedCode.CONSISTENT_STOCK)]
    if earned is Tier.MANUAL and not held_by_stock:
        status = TierStatus.INSUFFICIENT_DATA
    elif stale:
        status = TierStatus.STALE
    elif inconsistent:
        status = TierStatus.INCONSISTENT_STOCK
    else:
        status = TierStatus.OK

    missing = list(needs[Tier(tier + 1)]) if tier < Tier.SEASONAL else []
    if stale:
        missing.append(Need(NeedCode.RECENT_DATA))
    return TierResult(
        key=series.key,
        as_of=as_of,
        tier=tier,
        status=status,
        reasons=tuple(reasons),
        needs=tuple(missing),
        demoted_from=earned if demoted else None,
        last_data_date=last_data,
    )
