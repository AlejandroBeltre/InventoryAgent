"""The choice of the model: by rule at tier 1, by backtest above, always with its reason."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from test_forecaster_contract import series

from engine.backtest import (
    Accuracy,
    BacktestConfig,
    BacktestResult,
    BacktestStatus,
    ModelBacktest,
    backtest,
)
from engine.forecasting import Covariate, ForecastRequest, registry
from engine.selection import (
    CANDIDATES,
    INTERMITTENT,
    INTERMITTENT_MIN_WEEKS,
    SEASONAL_CANDIDATES,
    ChoiceReason,
    ModelChoice,
    backtest_config,
    candidates,
    choose_model,
    default_model,
    may_use,
)
from engine.tiers import Tier

HISTORY = series([5, 7, 4, 8] * 15)
EMPTY = backtest([ForecastRequest(HISTORY, 2)], [])[0]


def judged(
    name: str, pinball: str | None, status: str = "OK", covariates: tuple[str, ...] = ()
) -> ModelBacktest:
    def accuracy(value: str) -> Accuracy:
        loss = Decimal(value)
        return Accuracy(24, loss, loss, loss, loss, None, None)

    return ModelBacktest(
        name=name,
        parameters={},
        library_versions={},
        covariates=covariates,
        status=BacktestStatus(status),
        accuracy=None if pinball is None else accuracy(pinball),
        baseline=None if pinball is None else accuracy("2"),
    )


def choose(*models: ModelBacktest, tier: Tier = Tier.CALIBRATED) -> ModelChoice:
    baseline = judged("naive_baseline", "2")
    return choose_model(tier, HISTORY, replace(EMPTY, models=(baseline, *models)))


@pytest.mark.parametrize("tier", [Tier.CALIBRATED, Tier.SEASONAL])
def test_the_lowest_loss_wins_and_is_kept_next_to_the_baseline(tier: Tier) -> None:
    choice = choose(judged("a", "1.5"), judged("b", "1.2"), judged("c", "1.9"), tier=tier)
    assert choice == ModelChoice("b", ChoiceReason.BEST_BACKTEST, Decimal("1.2"), Decimal(2))
    assert not choice.low_confidence


@pytest.mark.parametrize("loss", ["2", "2.1"])
def test_a_model_has_to_beat_the_baseline(loss: str) -> None:
    choice = choose(judged("a", loss))
    assert choice == ModelChoice(
        "naive_baseline", ChoiceReason.BASELINE_NOT_BEATEN, Decimal(2), Decimal(2)
    )
    assert not choice.low_confidence


def test_the_first_of_two_equal_models_wins() -> None:
    assert choose(judged("a", "1.5"), judged("b", "1.5")).model_name == "a"


def test_a_model_that_missed_some_dates_cannot_win() -> None:
    models = judged("a", "0.1", "PARTIAL"), judged("b", None, "FAILED"), judged("c", "1.5")
    assert choose(*models).model_name == "c"


@pytest.mark.parametrize(
    ("without", "given", "kept"),
    [("1.5", "1.4", True), ("1.5", "1.5", False), ("1.5", "1.6", False), ("1.1", "1.2", False)],
)
def test_covariates_are_kept_only_if_they_win(without: str, given: str, kept: bool) -> None:
    choice = choose(judged("a", without), judged("a", given, covariates=("holidays",)))
    assert choice.covariates == (("holidays",) if kept else ())
    assert choice.error == Decimal(min(without, given))


def test_covariates_need_the_same_model_without_them_to_compare_with() -> None:
    given = judged("a", "0.1", covariates=("holidays",))
    assert choose(judged("a", "0.2", "PARTIAL"), given, judged("b", "1.5")).model_name == "b"
    # Another model that did better without covariates wins over both.
    assert choose(
        judged("a", "1.5"), judged("a", "1.4", covariates=("x",)), judged("b", "1.3")
    ) == (ModelChoice("b", ChoiceReason.BEST_BACKTEST, Decimal("1.3"), Decimal(2)))


def test_a_second_group_has_to_beat_the_first() -> None:
    plain, first = judged("a", "1.5"), judged("a", "1.4", covariates=("h",))
    assert choose(plain, first, judged("a", "1.3", covariates=("h", "r"))).covariates == ("h", "r")
    assert choose(plain, first, judged("a", "1.4", covariates=("h", "r"))).covariates == ("h",)
    gap = judged("a", "1.4", "PARTIAL", covariates=("h",))
    assert choose(plain, gap, judged("a", "0.1", covariates=("h", "r"))).covariates == ()


def test_the_chosen_model_gets_only_the_covariates_that_won() -> None:
    signal = Covariate("holidays", (0.0, 1.0) * 30, (0.0, 1.0))
    request = ForecastRequest(HISTORY, 2, covariates=(signal,))
    kept = choose(judged("a", "1.5"), judged("a", "1.4", covariates=("holidays",)))
    assert kept.request_for(request) == request
    assert choose(judged("a", "1.5")).request_for(request) == replace(request, covariates=())
    with pytest.raises(ValueError, match="lacks"):
        kept.request_for(replace(request, covariates=()))
    with pytest.raises(ValueError, match="win a backtest"):
        ModelChoice("a", ChoiceReason.TIER_DEFAULT, covariates=("holidays",))


def test_tier_1_gets_its_default_model_with_low_confidence() -> None:
    choice = choose_model(Tier.BASELINE, HISTORY)
    assert choice == ModelChoice("naive", ChoiceReason.TIER_DEFAULT)
    assert choice.low_confidence


def test_without_a_possible_backtest_the_default_model_says_so() -> None:
    request = ForecastRequest(HISTORY, 40)
    (result,) = backtest([request], [])
    assert result.status is BacktestStatus.INSUFFICIENT_DATA
    choice = choose_model(Tier.CALIBRATED, HISTORY, result)
    assert choice == ModelChoice("auto_ets", ChoiceReason.BACKTEST_NOT_POSSIBLE)
    assert choice.low_confidence


@pytest.mark.parametrize(
    ("tier", "result"),
    [
        (Tier.BASELINE, EMPTY),
        (Tier.CALIBRATED, None),
        (Tier.CALIBRATED, replace(EMPTY, data_cutoff=EMPTY.origins[0])),
    ],
)
def test_a_backtest_that_does_not_belong_is_refused(
    tier: Tier, result: BacktestResult | None
) -> None:
    with pytest.raises(ValueError):
        choose_model(tier, HISTORY, result)


@pytest.mark.parametrize(
    ("reason", "error"),
    [(ChoiceReason.TIER_DEFAULT, Decimal(1)), (ChoiceReason.BEST_BACKTEST, None)],
)
def test_a_choice_has_errors_exactly_when_a_backtest_made_it(
    reason: ChoiceReason, error: Decimal | None
) -> None:
    with pytest.raises(ValueError):
        ModelChoice("a", reason, error, error)


# --- the seasonal gate (FR-C5) ---------------------------------------------------------------


def test_only_the_top_tier_gets_seasonal_candidates() -> None:
    assert registry.seasonal_names() == set(SEASONAL_CANDIDATES)
    assert candidates(Tier.MANUAL) == candidates(Tier.BASELINE) == ()
    assert candidates(Tier.CALIBRATED) == CANDIDATES
    assert candidates(Tier.SEASONAL) == (*CANDIDATES, *SEASONAL_CANDIDATES)
    for tier in Tier:
        for name in registry.names():
            seasonal = name in SEASONAL_CANDIDATES
            assert may_use(tier, name) is (tier is Tier.SEASONAL or not seasonal)


@pytest.mark.parametrize("name", SEASONAL_CANDIDATES)
def test_a_seasonal_model_is_refused_below_the_top_tier_even_if_it_lost(name: str) -> None:
    for loss in ("0.1", "9"):
        with pytest.raises(ValueError, match=name):
            choose(judged(name, loss), judged("a", "1"), tier=Tier.CALIBRATED)
    assert choose(judged(name, "0.1"), tier=Tier.SEASONAL).model_name == name


@pytest.mark.parametrize("tier", [t for t in Tier if t >= Tier.BASELINE])
@pytest.mark.parametrize("demand", [[5] * 120, [5, 0] * 60])
def test_the_default_model_is_never_seasonal(tier: Tier, demand: list[int | None]) -> None:
    assert default_model(tier, series(demand)) not in registry.seasonal_names()


def test_the_backtest_covers_a_year_at_the_top_tier_only() -> None:
    assert backtest_config(Tier.CALIBRATED) == BacktestConfig()
    config = backtest_config(Tier.SEASONAL)
    assert 48 <= config.max_origins * config.step_weeks <= 52
    needed = max(registry.create(name).min_observed_weeks for name in SEASONAL_CANDIDATES)
    assert config.min_train_weeks >= needed


# --- the candidates --------------------------------------------------------------------------


def test_the_candidates_of_tier_2_run() -> None:
    assert "naive_baseline" not in candidates(Tier.SEASONAL)
    models = [registry.create(name) for name in CANDIDATES]
    (result,) = backtest([ForecastRequest(HISTORY, 2)], models)
    assert {m.status for m in result.models} == {BacktestStatus.OK}
    choice = choose_model(Tier.CALIBRATED, HISTORY, result)
    assert choice.error is not None and choice.baseline_error is not None
    assert choice.error <= choice.baseline_error


@pytest.mark.parametrize(
    ("demand", "tier", "model"),
    [
        ([5] * 20, Tier.BASELINE, "naive"),
        ([5] * 60, Tier.CALIBRATED, "auto_ets"),
        ([5] * 110, Tier.SEASONAL, "auto_ets"),
        ([5, 0] * 10, Tier.BASELINE, "tsb"),
        ([5, 0] * 30, Tier.CALIBRATED, "tsb"),
        ([5, 0] * 7, Tier.BASELINE, "naive"),  # too short for tsb
        ([5] * 15 + [0] * 4, Tier.BASELINE, "naive"),  # 19 weeks, 15 with sales: 1.27
        ([5] * 15 + [0] * 5, Tier.BASELINE, "tsb"),  # 1.33
        ([5, None] * 16, Tier.BASELINE, "naive"),  # a stockout is not a week without sales
    ],
)
def test_the_default_model_follows_the_tier_and_the_demand(
    demand: list[int | None], tier: Tier, model: str
) -> None:
    assert default_model(tier, series(demand)) == model


def test_the_minimum_of_the_intermittent_model_is_its_own() -> None:
    assert registry.create(INTERMITTENT).min_observed_weeks == INTERMITTENT_MIN_WEEKS
