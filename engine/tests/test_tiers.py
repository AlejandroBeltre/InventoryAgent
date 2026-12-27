from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from engine.stockouts import (
    RecordedPeriod,
    SeriesKey,
    SkuStockHistory,
    Status,
    StockAdjustmentEntry,
    StockCount,
)
from engine.synthetic import MIN_DAYS, Archetype, SeriesSpec, simulate
from engine.tiers import (
    Need,
    NeedCode,
    PurchaseEntry,
    Tier,
    TierConfig,
    TierReason,
    TierResult,
    TierStatus,
    assign_tier,
)
from engine.weekly import PlanningHorizon, SaleEntry, SkuHistory, build_weekly_series

K = SeriesKey("sku1", "loc1")
HORIZON = PlanningHorizon(lead_time_days=7, review_period_days=7)  # the minimum is 42 days
AS_OF = date(2026, 1, 4)  # a Sunday, so the last week is complete


def monday(weeks_back: int) -> date:
    """The Monday of a complete week; 1 is the week that ends on the cutoff."""
    return AS_OF - timedelta(days=7 * weeks_back - 1)


def weekly(weeks: int, *, until: int = 0) -> list[date]:
    """Every Monday from `weeks` weeks back, leaving out the last `until` weeks."""
    return [monday(back) for back in range(weeks, until, -1)]


def bought(days: int, *, received: bool = True) -> PurchaseEntry:
    """A purchase whose history is `days` days long at the cutoff, both ends included."""
    ordered = AS_OF - timedelta(days=days - 1)
    return PurchaseEntry(ordered, ordered + timedelta(days=5) if received else None)


OLD_PURCHASE = bought(364)


def tier_of(
    sales: Sequence[date],
    counts: Sequence[date] | Sequence[StockCount] = (),
    *,
    purchases: Sequence[PurchaseEntry] = (OLD_PURCHASE,),
    adjustments: Sequence[StockAdjustmentEntry] = (),
    recorded: Sequence[RecordedPeriod] = (),
    as_of: date = AS_OF,
    horizon: PlanningHorizon | None = HORIZON,
    config: TierConfig | None = None,
) -> TierResult:
    stock = SkuStockHistory(
        K,
        [c if isinstance(c, StockCount) else StockCount(c, 50) for c in counts],
        adjustments,
        recorded,
    )
    history = SkuHistory(stock, [SaleEntry(day, 2) for day in sales])
    series = build_weekly_series(history, as_of=as_of)
    return assign_tier(
        history, series, purchases=purchases, horizon=horizon, config=config or TierConfig()
    )


def full(weeks: int, **options: Any) -> TierResult:
    """An item with a sale and a stock count in each week."""
    return tier_of(weekly(weeks), weekly(weeks), **options)


# --- the threshold of each tier -------------------------------------------------------------


@pytest.mark.parametrize(
    ("weeks", "tier", "needs"),
    [
        (7, Tier.MANUAL, (Need(NeedCode.WEEKS_WITH_SALES, 7, 8),)),
        (8, Tier.BASELINE, None),
        (51, Tier.BASELINE, None),
        (52, Tier.CALIBRATED, (Need(NeedCode.HISTORY_WEEKS, 52, 104),)),
        (103, Tier.CALIBRATED, (Need(NeedCode.HISTORY_WEEKS, 103, 104),)),
        (104, Tier.SEASONAL, ()),
        (160, Tier.SEASONAL, ()),
    ],
)
def test_the_tier_follows_the_length_of_the_history(
    weeks: int, tier: Tier, needs: tuple[Need, ...] | None
) -> None:
    r = full(weeks)
    assert r.tier is tier
    assert r.can_forecast is (tier is not Tier.MANUAL)
    assert r.status is (TierStatus.OK if r.can_forecast else TierStatus.INSUFFICIENT_DATA)
    assert r.demoted_from is None
    if needs is not None:
        assert r.needs == needs


def test_a_baseline_item_is_told_everything_that_is_missing() -> None:
    r = tier_of(weekly(51), weekly(40), purchases=[bought(363)])
    assert r.tier is Tier.BASELINE
    assert r.reasons == (TierReason.MEETS_BASELINE,)
    assert r.needs == (
        Need(NeedCode.HISTORY_WEEKS, 51, 52),
        Need(NeedCode.PURCHASE_HISTORY_DAYS, 363, 364),
        Need(NeedCode.VERIFIED_STOCK_WEEKS, 40, 52),
    )


@pytest.mark.parametrize(
    ("lead", "tier"),
    # 10 weeks are 70 days: enough for a horizon of 23 days (69), not for one of 24 (72).
    [(16, Tier.BASELINE), (17, Tier.MANUAL)],
)
def test_the_minimum_is_three_planning_horizons(lead: int, tier: Tier) -> None:
    r = full(10, horizon=PlanningHorizon(lead, 7))
    assert r.tier is tier
    if tier is Tier.MANUAL:
        assert r.status is TierStatus.INSUFFICIENT_DATA
        assert r.needs == (Need(NeedCode.USABLE_HISTORY_DAYS, 70, 72),)


def test_without_a_lead_time_there_is_no_forecast_however_long_the_history() -> None:
    result = full(110, horizon=None)
    assert (result.tier, result.status) == (Tier.MANUAL, TierStatus.INSUFFICIENT_DATA)
    assert result.needs == (Need(NeedCode.SUPPLIER_LEAD_TIME),)
    assert full(3, horizon=None).needs == (
        Need(NeedCode.SUPPLIER_LEAD_TIME),
        Need(NeedCode.WEEKS_WITH_SALES, 3, 8),
    )


def test_exactly_three_horizons_are_enough() -> None:
    assert full(9, horizon=PlanningHorizon(14, 7)).tier is Tier.BASELINE  # 63 days of 63


def test_a_long_horizon_holds_back_the_higher_tiers_too() -> None:
    r = full(60, horizon=PlanningHorizon(134, 7))  # 3 x 141 = 423 days; there are 420
    assert (r.tier, r.status) == (Tier.MANUAL, TierStatus.INSUFFICIENT_DATA)


@pytest.mark.parametrize(("with_sales", "tier"), [(7, Tier.MANUAL), (8, Tier.BASELINE)])
def test_weeks_without_sales_do_not_count_as_weeks_with_sales(with_sales: int, tier: Tier) -> None:
    sales = [monday(back) for back in range(30, 30 - 2 * with_sales, -2)]
    assert tier_of(sales, weekly(30)).tier is tier


def test_two_sales_in_one_week_are_one_week() -> None:
    sales = [day + timedelta(days=extra) for day in weekly(7) for extra in (0, 3)]
    assert tier_of(sales, weekly(7)).needs == (Need(NeedCode.WEEKS_WITH_SALES, 7, 8),)


def test_stockout_weeks_do_not_count_for_the_minimum() -> None:
    out = [RecordedPeriod(monday(3), monday(3))]
    assert tier_of(weekly(9), weekly(9), recorded=out).tier is Tier.BASELINE
    r = tier_of(weekly(8), weekly(8), recorded=out)
    assert r.tier is Tier.MANUAL
    assert r.needs == (Need(NeedCode.WEEKS_WITH_SALES, 7, 8),)


def test_stockout_weeks_count_for_the_length_and_as_verified() -> None:
    out = [RecordedPeriod(monday(20), monday(11))]
    assert tier_of(weekly(52), weekly(52), recorded=out).tier is Tier.CALIBRATED


@pytest.mark.parametrize("sales", [[], [AS_OF + timedelta(days=1)]])
def test_an_item_without_sales_is_insufficient(sales: list[date]) -> None:
    r = tier_of(sales, weekly(60))
    assert (r.tier, r.status) == (Tier.MANUAL, TierStatus.INSUFFICIENT_DATA)
    assert r.reasons == (TierReason.BELOW_MINIMUM,)
    assert r.needs == (
        Need(NeedCode.USABLE_HISTORY_DAYS, 0, 42),
        Need(NeedCode.WEEKS_WITH_SALES, 0, 8),
    )


def test_an_item_without_any_record_is_insufficient_and_not_stale() -> None:
    r = tier_of([], purchases=[])
    assert r.status is TierStatus.INSUFFICIENT_DATA
    assert r.reasons == (TierReason.BELOW_MINIMUM,)
    assert r.last_data_date is None


# --- stock and purchase history for tier 2 --------------------------------------------------


def test_without_stock_counts_an_item_stays_at_baseline() -> None:
    r = tier_of(weekly(120))
    assert (r.tier, r.status) == (Tier.BASELINE, TierStatus.OK)
    assert r.needs == (Need(NeedCode.VERIFIED_STOCK_WEEKS, 0, 52),)


def test_recorded_stockouts_without_counts_do_not_verify_the_other_weeks() -> None:
    r = tier_of(weekly(120), recorded=[RecordedPeriod(monday(30), monday(29))])
    assert r.needs == (Need(NeedCode.VERIFIED_STOCK_WEEKS, 2, 52),)


@pytest.mark.parametrize(("counted", "tier"), [(51, Tier.BASELINE), (52, Tier.SEASONAL)])
def test_a_year_of_verified_stock_is_needed(counted: int, tier: Tier) -> None:
    assert tier_of(weekly(120), weekly(counted)).tier is tier


@pytest.mark.parametrize(
    ("purchases", "days"),
    [
        ([], 0),
        ([bought(363)], 363),
        ([bought(500, received=False)], 0),
        ([PurchaseEntry(monday(60), AS_OF + timedelta(days=1))], 0),  # arrives after the cutoff
        ([bought(500, received=False), bought(100)], 100),
    ],
)
def test_a_year_of_received_purchases_is_needed(purchases: list[PurchaseEntry], days: int) -> None:
    r = full(104, purchases=purchases)
    assert r.tier is Tier.BASELINE
    assert r.needs == (Need(NeedCode.PURCHASE_HISTORY_DAYS, days, 364),)


def test_a_purchase_received_on_the_cutoff_counts() -> None:
    assert full(52, purchases=[PurchaseEntry(monday(52), AS_OF)]).tier is Tier.CALIBRATED


def test_a_purchase_received_before_it_was_ordered_is_refused() -> None:
    with pytest.raises(ValueError, match="before it was ordered"):
        PurchaseEntry(AS_OF, AS_OF - timedelta(days=1))


# --- stale data -----------------------------------------------------------------------------


@pytest.mark.parametrize(("days", "stale"), [(35, False), (36, True)])
def test_data_is_stale_after_the_configured_days(days: int, stale: bool) -> None:
    last = weekly(60)[-1]
    r = tier_of(weekly(60), weekly(60), as_of=last + timedelta(days=days))
    assert r.last_data_date == last
    if stale:
        assert (r.tier, r.status) == (Tier.BASELINE, TierStatus.STALE)
        assert r.demoted_from is Tier.CALIBRATED
        assert r.reasons == (TierReason.MEETS_CALIBRATED, TierReason.STALE_DATA)
        assert r.needs == (Need(NeedCode.RECENT_DATA),)
    else:
        assert (r.tier, r.status, r.demoted_from) == (Tier.CALIBRATED, TierStatus.OK, None)


@pytest.mark.parametrize(
    ("weeks", "earned", "tier"),
    [
        (120, Tier.SEASONAL, Tier.CALIBRATED),
        (60, Tier.CALIBRATED, Tier.BASELINE),
        (20, Tier.BASELINE, Tier.MANUAL),
    ],
)
def test_stale_data_lowers_each_tier_by_one(weeks: int, earned: Tier, tier: Tier) -> None:
    r = full(weeks, as_of=AS_OF + timedelta(days=100))
    assert (r.tier, r.demoted_from, r.status) == (tier, earned, TierStatus.STALE)
    assert r.can_forecast is (tier is not Tier.MANUAL)


def test_stale_data_below_the_minimum_stays_insufficient() -> None:
    r = full(5, as_of=AS_OF + timedelta(days=100))
    assert (r.tier, r.status, r.demoted_from) == (Tier.MANUAL, TierStatus.INSUFFICIENT_DATA, None)
    assert r.reasons == (TierReason.BELOW_MINIMUM, TierReason.STALE_DATA)
    assert r.needs[-1] == Need(NeedCode.RECENT_DATA)


def test_silence_does_not_add_history() -> None:
    # 40 weeks of data and then 80 weeks of nothing: 120 weeks in the series, 40 of history.
    r = full(40, as_of=AS_OF + timedelta(weeks=80))
    assert r.demoted_from is Tier.BASELINE


@pytest.mark.parametrize("source", ["sale", "count", "adjustment", "period"])
def test_any_sale_or_stock_record_keeps_the_data_fresh(source: str) -> None:
    recent = AS_OF - timedelta(days=3)
    old = weekly(80, until=10)
    r = tier_of(
        [*old, recent] if source == "sale" else old,
        [*old, recent] if source == "count" else old,
        adjustments=[StockAdjustmentEntry(recent, 1)] if source == "adjustment" else (),
        recorded=[RecordedPeriod(monday(20), recent)] if source == "period" else (),
    )
    assert r.last_data_date == recent
    assert r.status is TierStatus.OK


def test_purchases_and_future_records_do_not_keep_the_data_fresh() -> None:
    old = weekly(80, until=10)
    future = AS_OF + timedelta(days=1)
    r = tier_of([*old, future], [*old, future], purchases=[OLD_PURCHASE, bought(10)])
    assert (r.last_data_date, r.status) == (old[-1], TierStatus.STALE)


# --- a stock history that contradicts itself ------------------------------------------------

CONFLICT = [StockCount(monday(4), 10), StockCount(monday(4), 20)]


@pytest.mark.parametrize("weeks", [8, 52, 104])
def test_contradicting_stock_keeps_a_forecast_at_baseline_with_a_warning(weeks: int) -> None:
    r = tier_of(weekly(weeks), CONFLICT)
    assert (r.tier, r.status) == (Tier.BASELINE, TierStatus.INCONSISTENT_STOCK)
    assert r.can_forecast
    assert r.demoted_from is None
    assert r.reasons == (TierReason.MEETS_BASELINE, TierReason.INCONSISTENT_STOCK)
    assert r.needs[-1] == Need(NeedCode.CONSISTENT_STOCK)


def test_contradicting_stock_below_the_minimum_is_insufficient() -> None:
    r = tier_of(weekly(7), CONFLICT)
    assert (r.tier, r.status) == (Tier.MANUAL, TierStatus.INSUFFICIENT_DATA)
    assert TierReason.INCONSISTENT_STOCK in r.reasons
    assert r.needs == (Need(NeedCode.WEEKS_WITH_SALES, 7, 8),)


def test_stale_and_contradicting_shows_both() -> None:
    r = tier_of(weekly(60), CONFLICT, as_of=AS_OF + timedelta(days=100))
    assert (r.tier, r.status, r.demoted_from) == (Tier.MANUAL, TierStatus.STALE, Tier.BASELINE)
    assert r.reasons[1:] == (TierReason.STALE_DATA, TierReason.INCONSISTENT_STOCK)


def test_one_setting_refuses_items_with_contradicting_stock() -> None:
    strict = TierConfig(forecast_inconsistent_stock=False)
    r = tier_of(weekly(60), CONFLICT, config=strict)
    assert (r.tier, r.status) == (Tier.MANUAL, TierStatus.INCONSISTENT_STOCK)
    assert not r.can_forecast
    assert r.needs == (Need(NeedCode.CONSISTENT_STOCK),)
    assert tier_of(weekly(7), CONFLICT, config=strict).status is TierStatus.INSUFFICIENT_DATA


# --- configuration and wiring ---------------------------------------------------------------


def test_every_threshold_comes_from_the_configuration() -> None:
    assert full(8, config=TierConfig(min_weeks_with_sales=9)).tier is Tier.MANUAL
    assert full(8, config=TierConfig(min_horizons=5)).tier is Tier.MANUAL
    assert full(10, config=TierConfig(calibrated_weeks=10)).tier is Tier.CALIBRATED
    assert full(60, config=TierConfig(seasonal_weeks=60)).tier is Tier.SEASONAL
    late = AS_OF + timedelta(days=10)
    assert full(60, as_of=late, config=TierConfig(stale_after_days=5)).status is TierStatus.STALE


@pytest.mark.parametrize(
    "bad",
    [
        {"min_horizons": 0},
        {"min_weeks_with_sales": 1.5},
        {"stale_after_days": True},
        {"calibrated_weeks": -1},
        {"calibrated_weeks": 52, "seasonal_weeks": 51},
        {"forecast_inconsistent_stock": "no"},
    ],
)
def test_an_impossible_configuration_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        TierConfig(**bad)


def test_a_series_of_another_item_is_refused() -> None:
    history = SkuHistory(SkuStockHistory(K))
    other = SkuHistory(SkuStockHistory(SeriesKey("sku2", "loc1")))
    series = build_weekly_series(other, as_of=AS_OF)
    with pytest.raises(ValueError, match="sku2"):
        assign_tier(history, series, purchases=[], horizon=HORIZON)


@pytest.mark.parametrize("archetype", list(Archetype))
def test_two_synthetic_years_reach_the_top_tier(archetype: Archetype) -> None:
    mean = 0.3 if archetype is Archetype.INTERMITTENT else 12
    spec = SeriesSpec(archetype, mean, 7, Decimal(6), Decimal(6), inject_stockouts=True)
    # A few weeks more than two years, because the series starts at the first sale.
    made = simulate(spec, start=date(2024, 1, 1), days=MIN_DAYS + 56, seed="1")
    history = SkuHistory(
        SkuStockHistory(K, [StockCount(made.day(i), q) for i, q in enumerate(made.on_hand)]),
        [SaleEntry(made.day(i), q) for i, q in enumerate(made.sales) if q],
    )
    series = build_weekly_series(history, as_of=made.day(MIN_DAYS + 55))
    assert series.status is Status.OK
    r = assign_tier(
        history,
        series,
        purchases=[PurchaseEntry(p.ordered, p.received) for p in made.purchases],
        horizon=HORIZON,
    )
    assert (r.tier, r.status, r.needs) == (Tier.SEASONAL, TierStatus.OK, ())
