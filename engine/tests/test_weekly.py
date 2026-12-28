from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from engine.stockouts import (
    Granularity,
    IssueCode,
    RecordedPeriod,
    SeriesKey,
    SkuStockHistory,
    Status,
    StockAdjustmentEntry,
    StockCount,
    derive_sku_stockouts,
)
from engine.synthetic import MIN_DAYS, Archetype, SeriesSpec, simulate
from engine.weekly import (
    PlanningHorizon,
    SaleEntry,
    SkuHistory,
    WeeklySeries,
    WeekState,
    build_weekly_series,
    build_weekly_series_set,
    missing_sales_weeks,
    week_start,
)

K = SeriesKey("sku1", "loc1")
OBS, OUT, UNV = WeekState.OBSERVED, WeekState.STOCKOUT, WeekState.UNVERIFIED


def d(week: int, weekday: int = 0) -> date:
    """A day of week 0, 1, 2...; week 0 starts on Monday 2026-01-05 and weekday 6 is Sunday."""
    return date(2026, 1, 5) + timedelta(days=7 * week + weekday)


def build(
    sales: list[tuple[date, Any]],
    counts: list[StockCount] | None = None,
    *,
    as_of: date,
    adjustments: list[StockAdjustmentEntry] | None = None,
    recorded: list[RecordedPeriod] | None = None,
    client_last_sale: date | None = None,
) -> WeeklySeries:
    stock = SkuStockHistory(K, counts or [], adjustments or [], recorded or [])
    history = SkuHistory(stock, [SaleEntry(day, quantity) for day, quantity in sales])
    return build_weekly_series(history, as_of=as_of, client_last_sale=client_last_sale)


def demand(series: WeeklySeries) -> tuple[Any, ...]:
    return series.demand


def states(series: WeeklySeries) -> list[WeekState]:
    return [w.state for w in series.weeks]


def test_sales_are_summed_from_monday_to_sunday() -> None:
    r = build(
        [(d(0), 2), (d(0, 6), Decimal("0.5")), (d(0, 6), 1), (d(1), 7), (d(3, 2), 4)],
        [StockCount(d(0), 50), StockCount(d(3), 50)],
        as_of=d(3, 6),
    )
    assert r.status is Status.OK and r.stock_status is Status.OK
    assert [w.week_start for w in r.weeks] == [d(0), d(1), d(2), d(3)]
    assert demand(r) == (Decimal("3.5"), 7, 0, 4)
    assert states(r) == [OBS] * 4
    assert r.errors == r.warnings == ()


def test_a_stockout_week_is_missing_and_not_zero() -> None:
    r = build(
        [(d(0), 5), (d(1), 3), (d(4), 6)],
        [StockCount(d(0), 9), StockCount(d(1, 2), 0), StockCount(d(3), 20)],
        as_of=d(4, 6),
    )
    # Out of stock from Wednesday of week 1 to Sunday of week 2; week 3 is a real zero.
    assert demand(r) == (5, None, None, 0, 6)
    assert states(r) == [OBS, OUT, OUT, OBS, OBS]
    assert r.weeks[1].sold == 3


def test_a_recorded_period_masks_without_any_count() -> None:
    r = build([(d(0), 5), (d(2), 6)], recorded=[RecordedPeriod(d(1, 3), d(1, 4))], as_of=d(2, 6))
    assert r.status is Status.OK
    assert r.stock_status is Status.INSUFFICIENT_DATA
    assert states(r) == [UNV, OUT, UNV]
    assert demand(r) == (5, None, 6)
    assert [e.code for e in r.errors] == [IssueCode.NO_STOCK_COUNTS]


def test_an_open_stockout_masks_up_to_the_cutoff() -> None:
    r = build([(d(0), 5)], [StockCount(d(0), 9), StockCount(d(1), 0)], as_of=d(3, 6))
    assert demand(r) == (5, None, None, None)


def test_weeks_that_the_counts_do_not_cover_are_unverified() -> None:
    r = build(
        [(d(0), 5), (d(9), 1)],
        [StockCount(d(1, 2), 9), StockCount(d(2), 9), StockCount(d(9), 9)],
        as_of=d(9, 6),
    )
    # First count on the Wednesday of week 1; no count for 49 days between weeks 2 and 9.
    assert states(r) == [UNV, UNV] + [UNV] * 7 + [OBS]
    assert demand(r) == (5, 0, 0, 0, 0, 0, 0, 0, 0, 1)


def test_a_week_is_covered_from_a_count_on_its_monday() -> None:
    assert states(build([(d(0), 1)], [StockCount(d(0), 9)], as_of=d(0, 6))) == [OBS]
    assert states(build([(d(0), 1)], [StockCount(d(0, 1), 9)], as_of=d(0, 6))) == [UNV]


@pytest.mark.parametrize(("weekday", "weeks"), [(0, 1), (5, 1), (6, 2)])
def test_only_complete_weeks_are_in_the_series(weekday: int, weeks: int) -> None:
    r = build([(d(0), 5), (d(1), 2)], as_of=d(1, weekday))
    assert len(r.weeks) == weeks
    codes = [w.code for w in r.warnings]
    assert codes == ([] if weeks == 2 else [IssueCode.INCOMPLETE_WEEK_EXCLUDED])


def test_sales_after_the_cutoff_are_ignored_and_reported() -> None:
    r = build([(d(0), 5), (d(1), 2), (d(5), 9)], as_of=d(1, 2))
    assert demand(r) == (5,)
    assert [w.code for w in r.warnings] == [
        IssueCode.RECORDS_AFTER_AS_OF_IGNORED,
        IssueCode.INCOMPLETE_WEEK_EXCLUDED,
    ]


@pytest.mark.parametrize("sales", [[], [(d(1), 2)], [(d(4), 2)]])
def test_no_sale_in_a_complete_week_is_insufficient(sales: list[tuple[date, Any]]) -> None:
    r = build(sales, [StockCount(d(0), 9)], as_of=d(1, 3))
    assert r.status is Status.INSUFFICIENT_DATA
    assert r.weeks == ()
    assert r.errors[-1].code is IssueCode.NO_SALES


def test_weeks_before_the_first_sale_are_not_zero_demand() -> None:
    r = build([(d(3), 5)], [StockCount(d(0), 9)], as_of=d(3, 6))
    assert [w.week_start for w in r.weeks] == [d(3)]


def test_a_contradicting_stock_history_is_loud() -> None:
    r = build([(d(0), 5)], [StockCount(d(0), 9), StockCount(d(0), 0)], as_of=d(1, 6))
    assert r.status is Status.INCONSISTENT and r.stock_status is Status.INCONSISTENT
    assert r.errors[0].code is IssueCode.CONFLICTING_COUNTS
    assert states(r) == [UNV, UNV]


def test_sales_inside_a_stockout_are_reported() -> None:
    counts = [StockCount(d(0, 2), 0), StockCount(d(1), 9)]
    first_day = build([(d(0, 2), 5)], counts, as_of=d(1, 6))
    assert first_day.warnings == ()  # the last units, sold on the day it ran out
    later = build([(d(0, 2), 5), (d(0, 4), 1), (d(0, 4), 1)], counts, as_of=d(1, 6))
    assert later.demand[0] is None
    assert [(w.code, w.on) for w in later.warnings] == [(IssueCode.SALES_DURING_STOCKOUT, d(0, 4))]


@pytest.mark.parametrize(
    ("last_sale", "as_of", "missing"),
    [
        (d(3, 6), d(3, 6), []),  # the last complete week has sales
        (d(3, 0), d(4, 5), []),  # one sale is enough, and week 4 is not over
        (d(4, 1), d(4, 2), []),  # sales in the open week: nothing before them is missing
        (d(2, 6), d(3, 5), []),
        (d(2, 6), d(3, 6), [d(3)]),
        (d(1, 2), d(4, 1), [d(2), d(3)]),
        (d(5), d(3, 6), []),  # after the cutoff
    ],
)
def test_the_weeks_after_the_last_sale_of_the_client_are_missing(
    last_sale: date, as_of: date, missing: list[date]
) -> None:
    assert missing_sales_weeks(last_sale, as_of=as_of) == tuple(missing)


def test_missing_weeks_are_left_out_and_not_zero() -> None:
    # This item last sold in week 1 and another one in week 2: week 2 is a real zero here.
    sales, counts = [(d(0), 5), (d(1), 3)], [StockCount(d(w), 9) for w in range(5)]
    r = build(sales, counts, as_of=d(4, 6), client_last_sale=d(2, 3))
    assert (r.status, r.as_of, demand(r)) == (Status.OK, d(4, 6), (5, 3, 0))
    assert states(r) == [OBS, OBS, OBS]
    assert [(w.code, w.on) for w in r.warnings] == [(IssueCode.SALES_WEEKS_MISSING, d(3))]
    # With the sales of the client up to date, the same weeks are zeros.
    complete = build(sales, counts, as_of=d(4, 6), client_last_sale=d(4, 6))
    assert demand(complete) == (5, 3, 0, 0, 0) and complete.warnings == ()
    assert complete == build(sales, counts, as_of=d(4, 6))


def test_a_sale_that_arrives_after_the_last_sale_was_read_is_reported() -> None:
    r = build([(d(0), 5), (d(2), 3), (d(3), 1)], as_of=d(3, 2), client_last_sale=d(0))
    assert demand(r) == (5,)
    open_week, missing = r.warnings[-2:]
    assert open_week.code is IssueCode.INCOMPLETE_WEEK_EXCLUDED and open_week.on == d(3)
    assert missing.code is IssueCode.SALES_WEEKS_MISSING
    assert "1 later sale(s)" in missing.message


def test_the_order_of_the_records_does_not_matter() -> None:
    sales = [(d(0), 5), (d(1), 3), (d(4), 6)]
    counts = [StockCount(d(0), 9), StockCount(d(1, 2), 0), StockCount(d(3), 20)]
    assert build(sales, counts, as_of=d(4, 6)) == build(sales[::-1], counts[::-1], as_of=d(4, 6))


def test_items_and_locations_stay_separate_and_sorted() -> None:
    def one(item: str, location: str, quantity: int) -> SkuHistory:
        key = SeriesKey(item, location)
        return SkuHistory(SkuStockHistory(key), [SaleEntry(d(0), quantity)])

    result = build_weekly_series_set(
        [one("b", "x", 1), one("a", "y", 2), one("a", "x", 3)], as_of=d(0, 6)
    )
    assert [(r.key.item, r.key.location, demand(r)) for r in result] == [
        ("a", "x", (3,)),
        ("a", "y", (2,)),
        ("b", "x", (1,)),
    ]
    with pytest.raises(ValueError, match="duplicate"):
        build_weekly_series_set([one("a", "x", 1), one("a", "x", 2)], as_of=d(0, 6))


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "1", Decimal("NaN")])
def test_a_sale_quantity_must_be_exact_and_positive(bad: Any) -> None:
    with pytest.raises(ValueError):
        SaleEntry(d(0), bad)


@pytest.mark.parametrize(
    ("lead", "review", "days", "weeks"),
    [(7, 7, 14, 2), (0, 1, 1, 1), (0, 7, 7, 1), (1, 7, 8, 2), (10, 7, 17, 3), (45, 30, 75, 11)],
)
def test_the_horizon_is_lead_time_plus_review_period(
    lead: int, review: int, days: int, weeks: int
) -> None:
    horizon = PlanningHorizon(lead, review)
    assert (horizon.days, horizon.weeks) == (days, weeks)


@pytest.mark.parametrize(("lead", "review"), [(-1, 7), (7, 0), (1.5, 7), (7, True)])
def test_an_impossible_horizon_is_refused(lead: Any, review: Any) -> None:
    with pytest.raises(ValueError):
        PlanningHorizon(lead, review)


# --- against the synthetic histories, where the true demand is known ------------------------


@pytest.mark.parametrize("archetype", list(Archetype))
def test_masking_removes_lost_demand_from_a_synthetic_history(archetype: Archetype) -> None:
    mean = 0.3 if archetype is Archetype.INTERMITTENT else 12
    spec = SeriesSpec(archetype, mean, 7, Decimal(6), Decimal(6), inject_stockouts=True)
    start = date(2024, 1, 1)
    history = simulate(spec, start=start, days=MIN_DAYS, seed="1")
    stock = SkuStockHistory(
        K, [StockCount(history.day(i), q) for i, q in enumerate(history.on_hand)]
    )
    sales = [SaleEntry(history.day(i), q) for i, q in enumerate(history.sales) if q]
    as_of = history.day(MIN_DAYS - 1)
    r = build_weekly_series(SkuHistory(stock, sales), as_of=as_of)
    assert r.status is Status.OK and r.warnings == ()

    wanted: dict[date, Decimal] = {}
    for i, quantity in enumerate(history.demand):
        monday = week_start(history.day(i))
        wanted[monday] = wanted.get(monday, Decimal(0)) + quantity
    kept = [w for w in r.weeks if w.demand is not None]
    masked = [w for w in r.weeks if w.demand is None]
    assert all(w.state is OBS and w.demand == wanted[w.week_start] for w in kept)
    assert sum(w.sold for w in masked) < sum(wanted[w.week_start] for w in masked)

    # The masked weeks are the stockout weeks of S2-06, no more and no fewer.
    weekly = derive_sku_stockouts(stock, as_of=as_of, granularity=Granularity.WEEKLY)
    assert {w.week_start for w in masked} == {
        w.week_start
        for w in r.weeks
        if any(p.start <= w.week_start <= p.end for p in weekly.periods)
    }
