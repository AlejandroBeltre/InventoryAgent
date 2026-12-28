"""The rolling-origin backtest: hand-computed numbers, no look-ahead, explicit gaps."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from test_forecaster_contract import HISTORIES, MONDAY, series

from engine.backtest import (
    SEASONAL_BACKTEST_CONFIG,
    BacktestConfig,
    BacktestResult,
    BacktestStatus,
    ModelBacktest,
    backtest,
)
from engine.forecasting import (
    Covariate,
    Forecaster,
    ForecastRequest,
    ForecastStatus,
    QuantileLevels,
    Quantiles,
    SeriesFailure,
    registry,
)
from engine.stockouts import Status

STATSFORECAST = (
    "naive",
    "seasonal_naive",
    "seasonal_ets",
    "auto_ets",
    "auto_arima",
    "croston",
    "adida",
    "imapa",
    "tsb",
    "arima_011",
)
# Two origins one week apart, and a history short enough to compute by hand.
SMALL = BacktestConfig(max_origins=2, step_weeks=1, min_train_weeks=3, min_origins=1)

Answer = Callable[[ForecastRequest], "list[Quantiles] | SeriesFailure"]


class Scripted(Forecaster):
    """Answers with a function and remembers what it was asked."""

    name = "scripted"
    supports_covariates = True

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.asked: list[ForecastRequest] = []

    def _predict(
        self, requests: Sequence[ForecastRequest]
    ) -> Sequence[Sequence[Quantiles] | SeriesFailure]:
        self.asked += requests
        return [self.answer(request) for request in requests]


def always(low: float, median: float, high: float) -> Answer:
    return lambda request: [Quantiles(low, median, high)] * request.horizon_weeks


def one(
    values: Sequence[int | None],
    model: Forecaster,
    horizon: int = 2,
    config: BacktestConfig = SMALL,
) -> tuple[BacktestResult, ModelBacktest]:
    (result,) = backtest([ForecastRequest(series(values), horizon)], [model], config=config)
    assert result.status is BacktestStatus.OK, result.message
    assert [m.name for m in result.models] == ["naive_baseline", model.name]
    return result, result.models[1]


# --- the numbers -----------------------------------------------------------------------------


def test_the_measures_agree_with_a_calculation_by_hand() -> None:
    # Origins after 3 and 4 weeks. Compared weeks: 10 and 20, then 20 and 16.
    result, model = one([4, 6, 12, 10, 20, 16], Scripted(always(8, 12, 18)))
    assert result.origins == (MONDAY + timedelta(days=20), MONDAY + timedelta(days=27))
    assert result.scale == 4  # |6-4| and |12-6|, before the first origin only

    accuracy = model.accuracy
    assert accuracy is not None and accuracy.weeks == 4
    # Low, level 0.1:  0.1 * (2 + 12 + 12 + 8) / 4
    assert accuracy.pinball_low == Decimal("0.85")
    # Median:          0.5 * (2 + 8 + 8 + 4) / 4
    assert accuracy.pinball_median == Decimal("2.75")
    # High, level 0.9: (0.1 * 8 + 0.9 * 2 + 0.9 * 2 + 0.1 * 2) / 4
    assert accuracy.pinball_high == Decimal("1.15")
    assert accuracy.pinball == Decimal("1.583333")
    assert accuracy.mase == Decimal("1.375")  # a mean absolute error of 5.5
    assert accuracy.scaled_pinball == Decimal("0.395833")


def test_the_baseline_is_measured_on_the_same_weeks() -> None:
    result, model = one([4, 6, 12, 10, 20, 16], Scripted(always(8, 12, 18)))
    naive = result.models[0]
    assert naive.accuracy == naive.baseline == model.baseline
    assert naive.accuracy is not None and model.baseline is not None and model.accuracy is not None
    # It says 12 at the first origin and 10 at the second: errors 2, 8, 10 and 6.
    assert naive.accuracy.pinball_median == Decimal("3.25")
    assert naive.relative_pinball == 1
    ratio = model.relative_pinball
    assert ratio is not None
    assert float(ratio) == pytest.approx(float(model.accuracy.pinball / model.baseline.pinball))
    assert ratio < 1


def test_the_levels_of_the_request_are_used() -> None:
    request = ForecastRequest(series([5] * 3 + [15] * 3), 2, QuantileLevels(0.05, 0.975))
    (result,) = backtest([request], [Scripted(always(5, 10, 14))], config=SMALL)
    accuracy = result.models[1].accuracy
    assert accuracy is not None
    assert (accuracy.pinball_low, accuracy.pinball_high) == (Decimal("0.5"), Decimal("0.975"))


def test_a_perfect_model_has_no_error_and_a_perfect_baseline_gives_no_ratio() -> None:
    _, model = one([7] * 8, Scripted(always(7, 7, 7)))
    assert model.accuracy is not None and model.accuracy.pinball == 0
    assert model.relative_pinball is None  # the baseline was never wrong either


@pytest.mark.parametrize("before", [[5, 5, 5], [0, 0, 0], [5, None, 8]])
def test_without_a_scale_the_scaled_measures_are_missing_and_not_zero(
    before: list[int | None],
) -> None:
    result, model = one([*before, 9, 9, 9], Scripted(always(1, 2, 3)))
    assert result.scale is None
    assert model.accuracy is not None and model.accuracy.pinball > 0
    assert model.accuracy.mase is None and model.accuracy.scaled_pinball is None


# --- what a model may see --------------------------------------------------------------------


def test_a_model_never_sees_the_weeks_that_it_is_judged_on() -> None:
    model = Scripted(always(1, 2, 3))
    n = 12
    covariate = Covariate("promo", tuple(map(float, range(n))), (90.0, 91.0))
    history = series([*range(1, n + 1)])
    config = BacktestConfig(max_origins=3, step_weeks=2, min_train_weeks=4, min_origins=1)
    (result,) = backtest([ForecastRequest(history, 2, covariates=(covariate,))], [model])
    assert result.status is BacktestStatus.INSUFFICIENT_DATA and not model.asked
    (result,) = backtest(
        [ForecastRequest(history, 2, covariates=(covariate,))], [model], config=config
    )
    assert [len(r.series.weeks) for r in model.asked] == [6, 8, 10] * 2
    without, given = model.asked[:3], model.asked[3:]
    assert not any(r.covariates for r in without)
    for asked, origin in zip(given, result.origins, strict=True):
        cut = len(asked.series.weeks)
        assert asked.series.weeks == history.weeks[:cut]
        assert asked.series.as_of == origin == history.weeks[cut].week_start - timedelta(days=1)
        assert asked.covariates[0].past == covariate.past[:cut]
        assert asked.covariates[0].future == covariate.past[cut : cut + 2]
    assert [(m.name, m.covariates) for m in result.models] == [
        ("naive_baseline", ()),
        ("scripted", ()),
        ("scripted", ("promo",)),
    ]


def test_the_weeks_after_an_origin_change_its_score_and_not_its_forecast() -> None:
    values = [4, 6, 12, 10, 20, 16]
    models = [Scripted(always(1, 2, 3)) for _ in range(2)]
    one(values, models[0], config=replace(SMALL, max_origins=1))
    one([*values[:4], 900, 0], models[1], config=replace(SMALL, max_origins=1))
    assert [r.series.weeks for r in models[0].asked] == [r.series.weeks for r in models[1].asked]


def test_only_the_requests_with_covariates_and_the_models_that_take_them_are_tested_twice() -> None:
    history = series([1, 2] * 5)
    plain = ForecastRequest(history, 1)
    given = replace(plain, covariates=(Covariate("x", (0.0, 1.0) * 5, (0.0,)),))
    model = Scripted(always(1, 2, 3))
    models = [registry.create("naive"), model]
    first, second, third = backtest([plain, given, plain], models, config=SMALL)
    assert first.models == third.models
    assert [(m.name, m.covariates) for m in first.models[1:]] == [("naive", ()), ("scripted", ())]
    assert second.models[:-1] == first.models
    assert (second.models[-1].name, second.models[-1].covariates) == ("scripted", ("x",))


def test_a_covariate_that_nobody_knows_ahead_repeats_its_last_value() -> None:
    model = Scripted(always(1, 2, 3))
    rate = Covariate("rate", tuple(map(float, range(6))), (5.0, 5.0), known_ahead=False)
    request = ForecastRequest(series([1, 2] * 3), 2, covariates=(rate,))
    backtest([request], [model], config=SMALL)
    seen = [r.covariates[0] for r in model.asked if r.covariates]
    assert [(c.past, c.future) for c in seen] == [((0, 1, 2), (2, 2)), ((0, 1, 2, 3), (3, 3))]


def test_groups_of_covariates_are_added_one_after_the_other() -> None:
    def signal(name: str, group: str) -> Covariate:
        return Covariate(name, (0.0, 1.0) * 5, (0.0,), group=group)

    both = ForecastRequest(
        series([1, 2] * 5),
        1,
        covariates=(signal("a", "x"), signal("b", "x"), signal("c", "y")),
    )
    one_group = replace(both, covariates=(signal("c", "y"),))
    first, second = backtest([both, one_group], [Scripted(always(1, 2, 3))], config=SMALL)
    assert [m.covariates for m in first.models[1:]] == [(), ("a", "b"), ("a", "b", "c")]
    assert [m.covariates for m in second.models[1:]] == [(), ("c",)]


def test_a_covariate_is_judged_by_what_it_adds() -> None:
    demand = [20, 20, 20, 60] * 15
    promo = [float(value == 60) for value in demand]
    request = ForecastRequest(
        series(demand), 4, covariates=(Covariate("promo", tuple(promo), (0.0, 0.0, 0.0, 1.0)),)
    )
    (result,) = backtest([request], [registry.create("arima_011")])
    _, without, given = result.models
    assert without.accuracy is not None and given.accuracy is not None
    assert given.accuracy.pinball < without.accuracy.pinball / 10


# --- stockouts and origins -------------------------------------------------------------------


def test_stockout_weeks_are_not_compared() -> None:
    # The series helper records 1 sale in a stockout week; it must not count as demand.
    _, model = one([5, 6, 5, 6, None, 6], Scripted(always(6, 6, 6)))
    assert model.accuracy is not None
    assert model.accuracy.weeks == 2 and model.accuracy.pinball == 0


def test_an_origin_with_nothing_to_compare_is_left_out() -> None:
    result, _ = one([5, 6, 5, 6, None, None, 6], Scripted(always(6, 6, 6)), config=SMALL)
    assert [(o - MONDAY).days // 7 + 1 for o in result.origins] == [5]
    result, _ = one(
        [5, 6, 5, 6, None, None, 6],
        Scripted(always(6, 6, 6)),
        config=replace(SMALL, max_origins=3),
    )
    assert [(o - MONDAY).days // 7 + 1 for o in result.origins] == [3, 5]


def test_an_origin_with_too_little_known_demand_before_it_is_left_out() -> None:
    result, _ = one([5, None, None, 6, 7, 8], Scripted(always(6, 6, 6)))
    assert [(o - MONDAY).days // 7 + 1 for o in result.origins] == [4]


def test_the_default_origins_of_a_year() -> None:
    model = Scripted(always(1, 2, 3))
    (result,) = backtest([ForecastRequest(series([3, 4] * 26), 4)], [model])
    assert [len(r.series.weeks) for r in model.asked] == list(range(26, 49, 2))
    assert len(result.origins) == 12


@pytest.mark.parametrize(
    ("weeks", "horizon", "cuts"),
    [
        (104, 4, range(56, 101, 4)),  # the shortest history of the top tier: a whole year
        (156, 4, range(108, 153, 4)),
        (104, 34, range(54, 71, 4)),  # the longest horizon for this history (see TierConfig)
    ],
)
def test_the_seasonal_origins_cover_a_year(weeks: int, horizon: int, cuts: range) -> None:
    model = Scripted(always(1, 2, 3))
    request = ForecastRequest(series([3, 4] * (weeks // 2)), horizon)
    (result,) = backtest([request], [model], config=SEASONAL_BACKTEST_CONFIG)
    assert result.status is BacktestStatus.OK
    assert [len(r.series.weeks) for r in model.asked] == list(cuts)


def test_the_seasonal_models_can_forecast_every_seasonal_origin() -> None:
    models = [registry.create(name) for name in sorted(registry.seasonal_names())]
    (result,) = backtest(
        [ForecastRequest(series([3, 4] * 52), 4)], models, config=SEASONAL_BACKTEST_CONFIG
    )
    assert {m.status for m in result.models} == {BacktestStatus.OK}


def test_too_few_origins_give_no_numbers() -> None:
    model = Scripted(always(1, 2, 3))
    for values in ([3, 4] * 16, [], [5]):  # 32 weeks: origins after 26 and 28 only
        (result,) = backtest([ForecastRequest(series(values), 4)], [model])
        assert result.status is BacktestStatus.INSUFFICIENT_DATA
        assert result.message and not result.models and not result.origins
    assert not model.asked
    marked = replace(series([3, 4] * 30), status=Status.INSUFFICIENT_DATA)
    (result,) = backtest([ForecastRequest(marked, 4)], [model])
    assert result.status is BacktestStatus.INSUFFICIENT_DATA and not model.asked


# --- models that cannot forecast -------------------------------------------------------------


def test_a_model_that_misses_an_origin_is_partial_and_compared_on_the_rest() -> None:
    def second_only(request: ForecastRequest) -> list[Quantiles] | SeriesFailure:
        if len(request.series.weeks) == 3:
            return SeriesFailure("did not converge")
        return [Quantiles(20, 20, 20)] * 2

    result, model = one([4, 6, 12, 10, 20, 16], Scripted(second_only))
    assert model.status is BacktestStatus.PARTIAL
    (missed,) = model.missed
    assert (missed.cutoff, missed.status) == (result.origins[0], ForecastStatus.FAILED)
    assert missed.message == "did not converge"
    assert model.accuracy is not None and model.baseline is not None
    assert model.accuracy.weeks == model.baseline.weeks == 2
    assert model.accuracy.pinball_median == 1  # errors 0 and 4
    assert model.baseline.pinball_median == 4  # it said 10: errors 10 and 6
    assert model.baseline != result.models[0].accuracy


def test_a_model_without_any_forecast_has_no_numbers() -> None:
    _, failed = one([4, 6, 12, 10, 20, 16], Scripted(lambda request: SeriesFailure("no")))
    assert (failed.status, failed.accuracy, failed.baseline) == (BacktestStatus.FAILED, None, None)
    assert len(failed.missed) == 2 and failed.relative_pinball is None
    _, short = one([4, 6, 12, 10, 20, 16], registry.create("seasonal_naive"))
    assert short.status is BacktestStatus.INSUFFICIENT_DATA and short.accuracy is None
    assert all("needs 54" in m.message for m in short.missed)


def test_an_exception_of_a_model_is_not_hidden() -> None:
    def broken(request: ForecastRequest) -> list[Quantiles]:
        raise RuntimeError("out of memory")

    with pytest.raises(RuntimeError, match="out of memory"):
        one([4, 6, 12, 10, 20, 16], Scripted(broken))


def test_the_same_model_twice_is_refused() -> None:
    request = ForecastRequest(series([1, 2] * 5), 1)
    for names in (("naive", "naive"), ("naive_baseline",)):
        with pytest.raises(ValueError, match="twice"):
            backtest([request], [registry.create(name) for name in names], config=SMALL)
    variants = [registry.create("tsb"), registry.create("tsb", alpha_d=0.5)]
    (result,) = backtest([request], variants, config=SMALL)
    assert [m.parameters.get("alpha_d") for m in result.models] == [None, 0.2, 0.5]


@pytest.mark.parametrize(
    "wrong",
    [{"max_origins": 0}, {"step_weeks": True}, {"min_train_weeks": 1.5}, {"min_origins": 13}],
)
def test_a_wrong_configuration_is_refused(wrong: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        BacktestConfig(**wrong)


# --- the real models on the synthetic demand patterns ----------------------------------------


@pytest.fixture(scope="module")
def on_archetypes() -> dict[str, BacktestResult]:
    names = ("steady", "intermittent", "seasonal")
    requests = [ForecastRequest(HISTORIES[name], 4) for name in names]
    results = backtest(requests, [registry.create(name) for name in STATSFORECAST])
    return dict(zip(names, results, strict=True))


def test_every_model_is_measured_on_every_archetype(
    on_archetypes: dict[str, BacktestResult],
) -> None:
    for name, result in on_archetypes.items():
        assert result.status is BacktestStatus.OK and len(result.origins) == 12
        assert [m.name for m in result.models] == ["naive_baseline", *STATSFORECAST]
        for m in result.models:
            assert m.accuracy is not None and m.accuracy.mase is not None
            if m.name == "seasonal_naive":  # some of its weeks were stockouts a year before
                assert m.status in (BacktestStatus.OK, BacktestStatus.PARTIAL)
                assert all("stockout" in missed.message for missed in m.missed)
            else:
                assert m.status is BacktestStatus.OK, (name, m.name, m.missed)
                assert m.baseline == result.models[0].accuracy


def test_smoothing_beats_repeating_the_last_week_on_noise(
    on_archetypes: dict[str, BacktestResult],
) -> None:
    # Around a constant mean the last week is a noisy guess, so an average has to win.
    for name in ("steady", "intermittent"):
        for m in on_archetypes[name].models:
            if m.name not in ("naive_baseline", "naive", "seasonal_naive", "seasonal_ets"):
                assert m.relative_pinball is not None and m.relative_pinball < 1, (name, m.name)


def test_the_result_is_the_same_every_time_alone_or_in_a_batch(
    on_archetypes: dict[str, BacktestResult],
) -> None:
    models = [registry.create(name) for name in STATSFORECAST if name != "auto_arima"]
    batch = [ForecastRequest(HISTORIES[name], 4) for name in ("seasonal", "intermittent")]
    first = backtest(batch, models)
    assert first == backtest(batch, models)
    assert first == tuple(backtest([request], models)[0] for request in batch)
    assert first[0].models == tuple(
        m for m in on_archetypes["seasonal"].models if m.name != "auto_arima"
    )
    assert backtest([], models) == ()
