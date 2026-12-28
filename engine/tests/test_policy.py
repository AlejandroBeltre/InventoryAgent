"""The reorder policy (FR-D1): properties that hold for any input, and cases worked by hand."""

import math
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import accumulate
from statistics import NormalDist

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.forecasting import (
    ForecastRequest,
    ForecastResult,
    ForecastStatus,
    PeriodForecast,
    QuantileLevels,
    registry,
)
from engine.policy import (
    FORMULA_VERSION,
    OrderNumbers,
    PolicyReason,
    PolicyStatus,
    ReorderInputs,
    demand_total,
    packs_to_order,
    plan_order,
)
from engine.stockouts import SeriesKey, SkuStockHistory
from engine.weekly import PlanningHorizon, SaleEntry, SkuHistory, build_weekly_series

D = Decimal
MONDAY = date(2026, 1, 5)
Z90 = NormalDist().inv_cdf(0.9)
Week = tuple[str | Decimal, str | Decimal, str | Decimal]


def _periods(weeks: Sequence[Week]) -> tuple[PeriodForecast, ...]:
    return tuple(
        PeriodForecast(MONDAY + timedelta(days=7 * i), D(low), D(median), D(high))
        for i, (low, median, high) in enumerate(weeks)
    )


def _forecast(
    weeks: Sequence[Week], status: ForecastStatus = ForecastStatus.OK, *, missing: int = 0
) -> ForecastResult:
    """`missing`: how many of the weeks were over at the cutoff, without imported sales."""
    return ForecastResult(
        key=SeriesKey("item", "main"),
        status=status,
        model="any",
        parameters={},
        library_versions={},
        data_cutoff=MONDAY + timedelta(days=7 * missing - 1),
        levels=QuantileLevels(),
        periods=_periods(weeks),
    )


def _inputs(
    *,
    lead: int = 7,
    review: int = 7,
    level: str = "0.95",
    moq: str = "1",
    pack: str = "1",
    on_hand: str | None = "0",
    on_order: str = "0",
    stock_date: date = MONDAY - timedelta(days=1),
) -> ReorderInputs:
    return ReorderInputs(
        horizon=PlanningHorizon(lead, review),
        service_level=D(level),
        moq=D(moq),
        pack_size=D(pack),
        on_hand=None if on_hand is None else D(on_hand),
        stock_date=None if on_hand is None else stock_date,
        on_order=D(on_order),
    )


def _numbers(forecast: ForecastResult, inputs: ReorderInputs) -> OrderNumbers:
    numbers = plan_order(forecast, inputs).numbers
    assert numbers is not None
    return numbers


# --- for any input -----------------------------------------------------------------------------


def _quantity(smallest: str = "0", largest: str = "100000") -> st.SearchStrategy[Decimal]:
    return st.decimals(D(smallest), D(largest), places=3)


def _sorted_week(values: list[Decimal]) -> Week:
    low, median, high = sorted(values)
    return low, median, high


levels = st.decimals(D("0.5"), D("0.999"), places=3)
weekly = st.lists(_quantity(), min_size=3, max_size=3).map(_sorted_week)
forecasts = st.builds(_forecast, st.lists(weekly, min_size=6, max_size=12))
inputs_of_any_kind = st.builds(
    ReorderInputs,
    horizon=st.builds(PlanningHorizon, st.integers(0, 28), st.integers(1, 14)),
    service_level=levels,
    moq=_quantity("0.001"),
    pack_size=_quantity("0.001", "5000"),
    on_hand=_quantity("0", "1000000"),
    stock_date=st.just(MONDAY - timedelta(days=1)),
    on_order=_quantity(),
)


@given(forecasts, inputs_of_any_kind)
def test_an_order_is_whole_packs_that_cover_the_shortage_and_the_minimum(
    forecast: ForecastResult, inputs: ReorderInputs
) -> None:
    plan = plan_order(forecast, inputs)
    n = plan.numbers
    assert n is not None and inputs.on_hand is not None
    assert n.position == inputs.on_hand + inputs.on_order
    assert n.shortage == max(D(0), n.reorder_point - n.position)
    assert n.quantity == n.packs * inputs.pack_size
    assert n.reorder_point >= n.demand.expected >= 0
    assert (plan.status is PolicyStatus.ORDER) == (n.quantity > 0) == (n.shortage > 0)
    if n.quantity:
        needed = max(n.shortage, inputs.moq)
        assert needed <= n.quantity < needed + inputs.pack_size  # one pack fewer is not enough
    else:
        assert plan.status is PolicyStatus.NO_ORDER


@given(forecasts, inputs_of_any_kind, levels)
def test_a_higher_service_level_never_orders_less(
    forecast: ForecastResult, inputs: ReorderInputs, other: Decimal
) -> None:
    low, high = sorted([inputs.service_level, other])
    less = _numbers(forecast, replace(inputs, service_level=low))
    more = _numbers(forecast, replace(inputs, service_level=high))
    assert less.reorder_point <= more.reorder_point
    assert less.quantity <= more.quantity


@given(forecasts, inputs_of_any_kind, _quantity())
def test_more_stock_never_orders_more(
    forecast: ForecastResult, inputs: ReorderInputs, extra: Decimal
) -> None:
    before = _numbers(forecast, inputs)
    more_on_order = replace(inputs, on_order=inputs.on_order + extra)
    assert _numbers(forecast, more_on_order).quantity <= before.quantity


@given(forecasts, inputs_of_any_kind)
def test_a_longer_lead_time_never_lowers_the_reorder_point(
    forecast: ForecastResult, inputs: ReorderInputs
) -> None:
    faster = replace(inputs, horizon=PlanningHorizon(0, inputs.horizon.review_period_days))
    assert _numbers(forecast, faster).reorder_point <= _numbers(forecast, inputs).reorder_point


@given(st.lists(weekly, min_size=1, max_size=12), levels)
def test_the_total_never_exceeds_weeks_that_all_go_wrong_together(
    weeks: list[Week], level: Decimal
) -> None:
    """A week counts with the largest spread so far, because a shrinking one is not followed."""
    periods = _periods(weeks)
    total = demand_total(periods, QuantileLevels(), level)
    so_far = accumulate((float(p.high - p.median) / Z90 for p in periods), max)
    bound = float(total.expected) + NormalDist().inv_cdf(float(level)) * sum(so_far)
    assert float(total.at_level) <= bound * (1 + 1e-9) + 0.01


# --- the total, worked by hand -----------------------------------------------------------------


def _normal_week(mean: float, spread: float) -> Week:
    return tuple(D(str(round(mean + z * spread, 3))) for z in (-Z90, 0.0, Z90))  # type: ignore[return-value]


def _spread_of_total(weeks: Sequence[Week]) -> float:
    total = demand_total(_periods(weeks), QuantileLevels(), D("0.95"))
    return float(total.safety_stock) / NormalDist().inv_cdf(0.95)


def test_weeks_that_miss_on_their_own_add_their_squares() -> None:
    assert _spread_of_total([_normal_week(100, 10)] * 4) == pytest.approx(20, abs=0.01)


def test_a_random_walk_keeps_every_miss() -> None:
    """The week k ahead has spread sqrt(k); the total of 4 has variance 16 + 9 + 4 + 1."""
    weeks = [_normal_week(1000, 10 * math.sqrt(k)) for k in range(1, 5)]
    assert _spread_of_total(weeks) == pytest.approx(10 * math.sqrt(30), abs=0.01)


def test_exponential_smoothing_keeps_a_part_of_every_miss() -> None:
    """With smoothing 0.3, the week k ahead has variance 1 + (k - 1) * 0.09."""
    weeks = [_normal_week(1000, 10 * math.sqrt(1 + k * 0.09)) for k in range(4)]
    exact = 10 * math.sqrt(sum((1 + 0.3 * k) ** 2 for k in range(4)))
    assert _spread_of_total(weeks) == pytest.approx(exact, abs=0.02)


def test_one_week_at_the_level_of_the_forecast_is_its_high_quantile() -> None:
    total = demand_total(_periods([("60", "100", "140")]), QuantileLevels(), D("0.9"))
    assert (total.expected, total.at_level) == (D("100.000"), D("140.000"))


def test_demand_that_is_often_zero_is_not_expected_to_be_zero() -> None:
    total = demand_total(_periods([("0", "0", "6")] * 4), QuantileLevels(), D("0.5"))
    assert total.expected == D("7.306")  # 4 weeks * 6 units * 0.30443


def test_levels_next_to_the_median_are_refused() -> None:
    with pytest.raises(ValueError, match="too near the median"):
        demand_total(_periods([("1", "2", "3")]), QuantileLevels(0.4, 0.6), D("0.95"))


def test_no_weeks_are_refused() -> None:
    with pytest.raises(ValueError, match="no weeks"):
        demand_total((), QuantileLevels(), D("0.95"))


# --- the order, worked by hand -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("shortage", "moq", "pack", "packs"),
    [
        ("0", "10", "5", 0),
        ("0.001", "10", "5", 2),  # the minimum
        ("10", "10", "5", 2),  # exact
        ("10.001", "10", "5", 3),
        ("3", "10", "4", 3),  # the minimum is not a multiple of the pack
        ("0.3", "0.1", "0.1", 3),  # 0.1 * 3 is not 0.3 with floats
        ("2.5", "1", "0.75", 4),
        ("99999999999.999", "0.001", "0.001", 99999999999999),
    ],
)
def test_packs(shortage: str, moq: str, pack: str, packs: int) -> None:
    assert packs_to_order(D(shortage), D(moq), D(pack)) == packs


def test_the_pinned_numbers_of_this_formula_version() -> None:
    """If this fails because the formula changed, give it a new FORMULA_VERSION."""
    forecast = _forecast([("60", "100", "140"), ("50", "100", "150"), ("0", "0", "999")])
    plan = plan_order(forecast, _inputs(moq="50", pack="12", on_hand="80", on_order="24"))
    assert FORMULA_VERSION == plan.formula_version == "reorder-1"
    assert (plan.status, plan.reason) == (PolicyStatus.ORDER, PolicyReason.BELOW_REORDER_POINT)
    n = plan.numbers
    assert n is not None
    assert n.demand.expected == D("200.000")
    # Spreads 40 and 50 over 1.28155: sqrt(40^2 + (40 + 30)^2) * 1.64485 / 1.28155 = 103.4779
    assert n.reorder_point == D("303.478")
    assert (n.position, n.shortage) == (D("104"), D("199.478"))
    assert (n.packs, n.quantity) == (17, D("204"))


def test_a_position_at_the_reorder_point_orders_nothing() -> None:
    forecast = _forecast([("60", "100", "140")] * 2)
    point = _numbers(forecast, _inputs()).reorder_point
    plan = plan_order(forecast, _inputs(on_hand=str(point)))
    assert plan.reason is PolicyReason.ENOUGH_STOCK
    assert plan.numbers is not None and plan.numbers.quantity == 0


def test_a_forecast_of_zero_has_its_own_reason() -> None:
    plan = plan_order(_forecast([("0", "0", "0")] * 2), _inputs())
    assert (plan.status, plan.reason) == (PolicyStatus.NO_ORDER, PolicyReason.NO_DEMAND_EXPECTED)


def test_a_started_week_counts() -> None:
    forecast = _forecast([("10", "10", "10")] * 3)
    assert _numbers(forecast, _inputs(lead=7)).reorder_point == 20
    assert _numbers(forecast, _inputs(lead=8)).reorder_point == 30


# --- weeks whose sales are missing -------------------------------------------------------------

LATE = _forecast([("60", "100", "140")] * 4, missing=2)  # and then two weeks of horizon


@pytest.mark.parametrize(
    ("day", "weeks"),
    [
        (-1, 4),  # stock from before the missing weeks: both have left the shelf
        (5, 4),  # the first missing week was not over
        (6, 3),
        (13, 2),
        (15, 2),  # counted after the cutoff: the weeks of the horizon all stay
        (40, 2),
    ],
)
def test_missing_weeks_count_until_the_stock_was_counted(day: int, weeks: int) -> None:
    n = _numbers(LATE, _inputs(stock_date=MONDAY + timedelta(days=day)))
    assert n.demand.expected == 100 * weeks
    assert n.demand_from == MONDAY + timedelta(days=7 * (4 - weeks))


def test_the_missing_weeks_do_not_count_as_horizon() -> None:
    plan = plan_order(LATE, _inputs(lead=14))
    assert (plan.reason, plan.numbers) == (PolicyReason.FORECAST_TOO_SHORT, None)


def test_a_started_week_without_sales_yet_is_not_missing() -> None:
    forecast = replace(LATE, data_cutoff=MONDAY + timedelta(days=2))
    assert _numbers(forecast, _inputs()).demand.expected == 200


def test_stock_older_than_the_forecast_gives_no_plan() -> None:
    plan = plan_order(LATE, _inputs(stock_date=MONDAY - timedelta(days=2)))
    assert (plan.reason, plan.numbers) == (PolicyReason.STOCK_OUTDATED, None)
    assert plan.status is PolicyStatus.INSUFFICIENT_DATA


def test_a_miss_in_a_skipped_week_still_counts_after_it() -> None:
    """A random walk, weeks 3 and 4 only. Misses of weeks 1 to 4 count 2, 2, 2 and 1 times."""
    periods = _periods([_normal_week(1000, 10 * math.sqrt(k)) for k in range(1, 5)])
    total = demand_total(periods, QuantileLevels(), D("0.95"), skip=2)
    assert total.expected == 2000
    spread = float(total.safety_stock) / NormalDist().inv_cdf(0.95)
    assert spread == pytest.approx(10 * math.sqrt(13), abs=0.01)


# --- no numbers --------------------------------------------------------------------------------

WEEK: Week = ("1", "2", "3")


@pytest.mark.parametrize(
    ("forecast", "on_hand", "reason", "status"),
    [
        (None, "0", PolicyReason.NO_FORECAST, PolicyStatus.INSUFFICIENT_DATA),
        (
            _forecast([], ForecastStatus.INSUFFICIENT_DATA),
            "0",
            PolicyReason.NO_FORECAST,
            PolicyStatus.INSUFFICIENT_DATA,
        ),
        (
            _forecast([], ForecastStatus.FAILED),
            "0",
            PolicyReason.FORECAST_FAILED,
            PolicyStatus.FAILED,
        ),
        (
            _forecast([WEEK]),
            "0",
            PolicyReason.FORECAST_TOO_SHORT,
            PolicyStatus.INSUFFICIENT_DATA,
        ),
        (
            _forecast([WEEK] * 2),
            None,
            PolicyReason.STOCK_UNKNOWN,
            PolicyStatus.INSUFFICIENT_DATA,
        ),
    ],
)
def test_without_what_it_needs_there_are_no_numbers(
    forecast: ForecastResult | None, on_hand: str | None, reason: PolicyReason, status: PolicyStatus
) -> None:
    plan = plan_order(forecast, _inputs(on_hand=on_hand))
    assert (plan.reason, plan.status, plan.numbers) == (reason, status, None)
    assert plan.formula_version == FORMULA_VERSION


@pytest.mark.parametrize(
    "wrong",
    [
        {"level": "0.499"},
        {"level": "1"},
        {"level": "NaN"},
        {"moq": "0"},
        {"pack": "0"},
        {"pack": "-1"},
        {"moq": "1.0005"},
        {"on_hand": "-1"},
        {"on_hand": "Infinity"},
        {"on_order": "-0.001"},
    ],
)
def test_impossible_inputs_are_refused(wrong: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        _inputs(**wrong)  # type: ignore[arg-type]


def test_a_stock_without_its_date_is_refused() -> None:
    with pytest.raises(ValueError, match="together"):
        replace(_inputs(), stock_date=None)


def test_a_float_is_refused() -> None:
    with pytest.raises(ValueError, match="pack_size"):
        replace(_inputs(), pack_size=1.5)  # type: ignore[arg-type]


# --- with a real model -------------------------------------------------------------------------


def test_with_the_forecast_of_a_model() -> None:
    sales = [
        SaleEntry(MONDAY + timedelta(days=7 * week), D(20 + week * 7 % 11)) for week in range(40)
    ]
    history = SkuHistory(SkuStockHistory(SeriesKey("item", "main"), [], [], []), sales)
    series = build_weekly_series(history, as_of=MONDAY + timedelta(days=7 * 40 - 1))
    (forecast,) = registry.create("naive_baseline").forecast([ForecastRequest(series, 3)])
    n = _numbers(forecast, _inputs(lead=14, moq="24", pack="12", stock_date=series.as_of))
    summed_highs = sum(p.high for p in forecast.periods)
    assert sum(p.median for p in forecast.periods) < n.reorder_point
    assert (
        _numbers(forecast, _inputs(lead=14, level="0.9", stock_date=series.as_of)).reorder_point
        < summed_highs
    )
    assert n.quantity % 12 == 0
