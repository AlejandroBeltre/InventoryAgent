import time
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from engine.stockouts import (
    Granularity,
    IssueCode,
    PeriodSource,
    RecordedPeriod,
    SeriesKey,
    SkuStockHistory,
    Status,
    StockAdjustmentEntry,
    StockCount,
    StockoutSpan,
    UnknownSpan,
    derive_sku_stockouts,
    derive_stockout_periods,
)

K = SeriesKey("sku1", "loc1")


def d(n: int) -> date:
    """Day n of a fixed month (2026-01-01 is a Thursday)."""
    return date(2026, 1, 1) + timedelta(days=n - 1)


def hist(
    counts: list[StockCount] | None = None,
    adj: list[StockAdjustmentEntry] | None = None,
    rec: list[RecordedPeriod] | None = None,
    key: SeriesKey = K,
) -> SkuStockHistory:
    return SkuStockHistory(key, counts or [], adj or [], rec or [])


def span(
    a: int, b: int, open_ended: bool = False, source: PeriodSource = PeriodSource.DERIVED
) -> StockoutSpan:
    return StockoutSpan(d(a), d(b), open_ended, source)


def test_no_history_is_insufficient() -> None:
    r = derive_sku_stockouts(hist())
    assert r.status is Status.INSUFFICIENT_DATA
    assert r.periods == ()
    assert r.errors[0].code is IssueCode.NO_STOCK_COUNTS


def test_no_history_with_as_of_is_insufficient() -> None:
    r = derive_sku_stockouts(hist(), as_of=d(10))
    assert r.status is Status.INSUFFICIENT_DATA
    assert r.as_of == d(10)


def test_only_adjustments_is_insufficient() -> None:
    r = derive_sku_stockouts(hist(adj=[StockAdjustmentEntry(d(2), 5)]))
    assert r.status is Status.INSUFFICIENT_DATA


def test_recorded_only_is_insufficient_but_keeps_recorded() -> None:
    r = derive_sku_stockouts(hist(rec=[RecordedPeriod(d(2), d(4))]))
    assert r.status is Status.INSUFFICIENT_DATA
    assert r.periods == (span(2, 4, source=PeriodSource.RECORDED),)


def test_single_record_in_stock() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 5)]))
    assert r.status is Status.OK
    assert r.periods == ()
    assert r.unknown == ()


def test_zero_at_first_record_then_stock() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 0), StockCount(d(5), 10)]))
    assert r.periods == (span(1, 4),)


def test_zero_at_end_is_open_ended() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 5), StockCount(d(10), 0)]), as_of=d(15))
    assert r.periods == (span(10, 15, open_ended=True),)


def test_zero_at_last_record_without_as_of() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 5), StockCount(d(10), 0)]))
    assert r.periods == (span(10, 10, open_ended=True),)


def test_zero_then_replenishment_by_adjustment() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 0), StockCount(d(10), 5)], [StockAdjustmentEntry(d(4), 5)])
    )
    assert r.periods == (span(1, 3),)


def test_adjustment_to_zero_starts_stockout() -> None:
    r = derive_sku_stockouts(
        hist(
            [StockCount(d(1), 3), StockCount(d(10), 4)],
            [StockAdjustmentEntry(d(4), -3), StockAdjustmentEntry(d(7), 2)],
        )
    )
    assert r.periods == (span(4, 6),)


def test_adjustment_before_first_count_not_applied_and_warned() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(5), 0)], [StockAdjustmentEntry(d(2), 9)]))
    assert r.status is Status.OK
    assert r.periods == (span(5, 5, open_ended=True),)
    assert [w.code for w in r.warnings] == [IssueCode.ADJUSTMENT_BEFORE_FIRST_COUNT]


def test_adjustment_on_count_date_is_absorbed_by_count() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 0), StockCount(d(5), 1)], [StockAdjustmentEntry(d(1), 5)])
    )
    assert r.periods == (span(1, 4),)


def test_negative_carried_level_is_inconsistent() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 2), StockCount(d(9), 2)], [StockAdjustmentEntry(d(3), -5)])
    )
    assert r.status is Status.INCONSISTENT
    assert r.periods == ()
    assert r.errors[0].code is IssueCode.NEGATIVE_LEVEL
    assert r.errors[0].on == d(3)


def test_duplicate_identical_counts_merge_and_or_flags() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 5), StockCount(d(1), 5, is_stockout=True)]), as_of=d(3)
    )
    assert r.status is Status.OK
    assert r.periods == (span(1, 1, source=PeriodSource.RECORDED),)


def test_duplicate_conflicting_counts_inconsistent() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 5), StockCount(d(1), 0)]))
    assert r.status is Status.INCONSISTENT
    assert r.errors[0].code is IssueCode.CONFLICTING_COUNTS


def test_duplicate_adjustments_same_day_summed() -> None:
    adj = [StockAdjustmentEntry(d(3), -2), StockAdjustmentEntry(d(3), 2)]
    r = derive_sku_stockouts(hist([StockCount(d(1), 0), StockCount(d(6), 0)], adj))
    assert r.periods == (span(1, 6, open_ended=True),)


def test_flag_marks_date_even_when_on_hand_positive() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 7, is_stockout=True), StockCount(d(5), 7)]))
    assert r.periods == (span(1, 1, source=PeriodSource.RECORDED),)


def test_recorded_and_derived_overlap_merge_as_recorded_union() -> None:
    r = derive_sku_stockouts(
        hist(
            [StockCount(d(1), 0), StockCount(d(6), 5), StockCount(d(20), 5)],
            rec=[RecordedPeriod(d(4), d(9))],
        )
    )
    assert r.periods == (span(1, 9, source=PeriodSource.RECORDED),)


def test_recorded_adjacent_to_derived_merges() -> None:
    r = derive_sku_stockouts(
        hist(
            [StockCount(d(1), 0), StockCount(d(3), 5), StockCount(d(20), 5)],
            rec=[RecordedPeriod(d(3), d(4))],
        )
    )
    assert r.periods == (span(1, 4, source=PeriodSource.RECORDED),)


def test_recorded_period_cannot_say_in_stock() -> None:
    # Documented: recorded ranges only add. Zero on hand stays a stockout.
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 0), StockCount(d(5), 5)], rec=[RecordedPeriod(d(9), d(9))]),
        as_of=d(10),
    )
    assert r.periods == (span(1, 4), span(9, 9, source=PeriodSource.RECORDED))


def test_open_recorded_period_runs_to_as_of() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 5)], rec=[RecordedPeriod(d(3), None)]), as_of=d(8)
    )
    assert r.periods == (span(3, 8, open_ended=True, source=PeriodSource.RECORDED),)


def test_recorded_end_before_start_rejected() -> None:
    with pytest.raises(ValueError):
        RecordedPeriod(d(5), d(4))


def test_negative_on_hand_rejected() -> None:
    with pytest.raises(ValueError):
        StockCount(d(1), -1)


def test_zero_delta_rejected() -> None:
    with pytest.raises(ValueError):
        StockAdjustmentEntry(d(1), 0)


def test_future_records_ignored_and_warned() -> None:
    r = derive_sku_stockouts(
        hist(
            [StockCount(d(1), 5), StockCount(d(20), 0)],
            [StockAdjustmentEntry(d(25), -1)],
            [RecordedPeriod(d(22), d(23))],
        ),
        as_of=d(10),
    )
    assert r.status is Status.OK
    assert r.periods == ()
    assert r.warnings[0].code is IssueCode.RECORDS_AFTER_AS_OF_IGNORED
    assert "3 record(s)" in r.warnings[0].message


def test_all_counts_after_as_of_is_insufficient() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(20), 0)]), as_of=d(10))
    assert r.status is Status.INSUFFICIENT_DATA


def test_recorded_period_straddling_as_of_is_clipped_open() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 5)], rec=[RecordedPeriod(d(8), d(30))]), as_of=d(10)
    )
    assert r.periods == (span(8, 10, open_ended=True, source=PeriodSource.RECORDED),)


def test_long_gap_is_unknown_not_stockout() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 0), StockCount(d(60), 5)]), max_gap_days=30)
    assert r.periods == (span(1, 1),)
    assert r.unknown == (UnknownSpan(d(2), d(59)),)


def test_gap_exactly_max_is_still_carried() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 0), StockCount(d(11), 5)]), max_gap_days=10)
    assert r.periods == (span(1, 10),)
    assert r.unknown == ()


def test_trailing_gap_to_as_of_is_unknown() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 5)]), as_of=d(100), max_gap_days=30)
    assert r.unknown == (UnknownSpan(d(2), d(100)),)


def test_recorded_period_inside_unknown_gap_carves_it() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 5), StockCount(d(60), 5)], rec=[RecordedPeriod(d(10), d(20))]),
        max_gap_days=30,
    )
    assert r.periods == (span(10, 20, source=PeriodSource.RECORDED),)
    assert r.unknown == (UnknownSpan(d(2), d(9)), UnknownSpan(d(21), d(59)))


def test_weekly_snaps_to_monday_sunday_weeks() -> None:
    # 2026-01-01 is Thursday; day 1..2 -> week Mon 2025-12-29 .. Sun 2026-01-04
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 0), StockCount(d(3), 5)]), granularity=Granularity.WEEKLY
    )
    assert r.periods == (
        StockoutSpan(date(2025, 12, 29), date(2026, 1, 4), False, PeriodSource.DERIVED),
    )


def test_weekly_stockout_wins_over_unknown_and_merges() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), 0), StockCount(d(40), 5)]),
        granularity=Granularity.WEEKLY,
        max_gap_days=10,
    )
    assert r.periods[0].start == date(2025, 12, 29)
    assert r.periods[0].end == date(2026, 1, 4)
    assert r.unknown[0].start == date(2026, 1, 5)


def test_multiple_series_kept_separate_and_sorted() -> None:
    a = hist([StockCount(d(1), 0), StockCount(d(5), 5)], key=SeriesKey("b", "l1"))
    b = hist([StockCount(d(1), 5), StockCount(d(5), 5)], key=SeriesKey("a", "l2"))
    c = hist([StockCount(d(1), 0), StockCount(d(3), 5)], key=SeriesKey("b", "l0"))
    out = derive_stockout_periods([a, b, c])
    assert [r.key for r in out] == [
        SeriesKey("a", "l2"),
        SeriesKey("b", "l0"),
        SeriesKey("b", "l1"),
    ]
    assert out[0].periods == ()
    assert out[1].periods == (span(1, 2),)
    assert out[2].periods == (span(1, 4),)


def test_duplicate_series_key_rejected() -> None:
    with pytest.raises(ValueError):
        derive_stockout_periods([hist(), hist()])


def test_one_bad_series_does_not_affect_another() -> None:
    bad = hist([StockCount(d(1), 1)], [StockAdjustmentEntry(d(2), -5)], key=SeriesKey("x", "l"))
    ok = hist([StockCount(d(1), 0), StockCount(d(3), 1)], key=SeriesKey("y", "l"))
    out = derive_stockout_periods([bad, ok], as_of=d(5))
    assert out[0].status is Status.INCONSISTENT
    assert out[1].status is Status.OK
    assert out[1].periods == (span(1, 2),)


def test_deterministic_regardless_of_input_order() -> None:
    counts = [StockCount(d(9), 5), StockCount(d(1), 0), StockCount(d(4), 0)]
    adj = [StockAdjustmentEntry(d(6), 1), StockAdjustmentEntry(d(5), 1)]
    a = derive_sku_stockouts(hist(counts, adj))
    b = derive_sku_stockouts(hist(list(reversed(counts)), list(reversed(adj))))
    assert a == b


def test_invalid_max_gap_rejected() -> None:
    with pytest.raises(ValueError):
        derive_sku_stockouts(hist([StockCount(d(1), 1)]), max_gap_days=0)


def test_long_history_performance() -> None:
    n = 5000
    counts = [StockCount(d(1) + timedelta(days=7 * i), 0 if i % 3 == 0 else 5) for i in range(n)]
    adj = [StockAdjustmentEntry(d(1) + timedelta(days=7 * i + 2), 1) for i in range(n)]
    start = time.perf_counter()
    r = derive_sku_stockouts(hist(counts, adj))
    assert time.perf_counter() - start < 2.0
    assert r.status is Status.OK
    assert len(r.periods) > 1000


# --- decimal quantities (S2-29) ---------------------------------------------------------


def test_decimal_adjustments_reach_exactly_zero() -> None:
    """With floats 0.3 - 0.1 - 0.2 is not 0 and the stockout would be missed."""
    r = derive_sku_stockouts(
        hist(
            [StockCount(d(1), Decimal("0.3")), StockCount(d(10), Decimal("4.500"))],
            [
                StockAdjustmentEntry(d(3), Decimal("-0.1")),
                StockAdjustmentEntry(d(5), Decimal("-0.2")),
            ],
        )
    )
    assert r.status is Status.OK
    assert r.periods == (span(5, 9),)


def test_the_smallest_quantity_is_in_stock() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), Decimal("0.001"))]), as_of=d(5))
    assert r.status is Status.OK and r.periods == ()


def test_a_level_a_thousandth_below_zero_is_inconsistent() -> None:
    r = derive_sku_stockouts(
        hist([StockCount(d(1), Decimal("2.5"))], [StockAdjustmentEntry(d(2), Decimal("-2.501"))])
    )
    assert r.status is Status.INCONSISTENT
    assert r.errors[0].code is IssueCode.NEGATIVE_LEVEL


def test_the_scale_of_a_quantity_does_not_matter() -> None:
    r = derive_sku_stockouts(hist([StockCount(d(1), 5), StockCount(d(1), Decimal("5.000"))]))
    assert r.status is Status.OK


def test_ten_thousand_decimal_adjustments_stay_exact() -> None:
    start = Decimal("99999999999.999")
    adj = [StockAdjustmentEntry(d(2), Decimal("-0.001")) for _ in range(10_000)]
    adj.append(StockAdjustmentEntry(d(2), -(start - 10)))
    r = derive_sku_stockouts(hist([StockCount(d(1), start)], adj), as_of=d(3))
    assert r.periods == (span(2, 3, open_ended=True),)


@pytest.mark.parametrize(
    "bad", [0.5, 1.0, True, "1", Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity")]
)
def test_inexact_quantities_are_refused(bad: Any) -> None:
    with pytest.raises(ValueError):
        StockCount(d(1), bad)
    with pytest.raises(ValueError):
        StockAdjustmentEntry(d(1), bad)
