"""The StatsForecast adapters. What holds for every model is in test_forecaster_contract.py."""

from __future__ import annotations

import math
import subprocess
import sys
from collections.abc import Sequence
from decimal import Decimal

import pytest
from test_forecaster_contract import series

from engine.forecasting import (
    Covariate,
    ForecastRequest,
    ForecastResult,
    ForecastStatus,
    QuantileLevels,
    UnsupportedCovariatesError,
    registry,
)

INTERMITTENT = ("adida", "croston", "imapa", "tsb")
MODELS = ("auto_arima", "auto_ets", "naive", "seasonal_ets", "seasonal_naive", *INTERMITTENT)


def run(
    model: str,
    values: Sequence[int | None],
    horizon: int = 4,
    levels: QuantileLevels | None = None,
    covariates: tuple[Covariate, ...] = (),
) -> ForecastResult:
    request = ForecastRequest(
        series(values), horizon, levels or QuantileLevels(), covariates=covariates
    )
    return registry.create(model).forecast([request])[0]


def medians(result: ForecastResult) -> list[float]:
    assert result.status is ForecastStatus.OK, result.message
    return [float(p.median) for p in result.periods]


def test_all_models_are_registered() -> None:
    assert set(MODELS) <= set(registry.names())


@pytest.mark.parametrize("model", [m for m in MODELS if m != "auto_arima"])
def test_only_arima_takes_covariates(model: str) -> None:
    covariate = Covariate("holiday", (0.0, 1.0) * 30, (1.0,))
    with pytest.raises(UnsupportedCovariatesError, match=model):
        run(model, [4, 5] * 30, 1, covariates=(covariate,))


# --- masked weeks ----------------------------------------------------------------------------


@pytest.mark.parametrize("model", MODELS)
def test_masked_weeks_are_not_read_as_zero(model: str) -> None:
    # AutoARIMA answers zero when it is given a NaN, so this is worth a test for every model.
    values: list[int | None] = [19, 20, 21, 20] * 30
    for week in (30, 31, 57, 90, 119):
        values[week] = None
    result = run(model, values)
    assert all(18 <= m <= 22 for m in medians(result))
    assert all(p.low >= 15 for p in result.periods)


def test_naive_agrees_with_the_baseline_written_by_hand() -> None:
    values = [10, 12, 10, 15, 9]
    for masked_at_end in (0, 3):
        history = [*values, *[None] * masked_at_end]
        assert run("naive", history).periods == run("naive_baseline", history).periods


# --- seasonal naive --------------------------------------------------------------------------


def yearly(*changed: tuple[int, int | None]) -> list[int | None]:
    """Two years: week 0 to 51 sells 100 to 151, and 10 more a year later."""
    values: list[int | None] = [100 + w % 52 + 10 * (w // 52) for w in range(104)]
    for week, value in changed:
        values[week] = value
    return values


def test_seasonal_naive_repeats_the_last_year() -> None:
    result = run("seasonal_naive", yearly(), 54)
    assert medians(result) == [*range(110, 162), 110, 111]
    # Every change is 10, so sigma is 10, and 10 times the square root of 2 a year later.
    assert result.periods[0].high == Decimal("122.816")
    assert result.periods[52].high == Decimal("128.124")


def test_seasonal_naive_goes_back_to_the_last_observed_year() -> None:
    result = run("seasonal_naive", yearly((53, None), (60, None)))
    assert medians(result) == [110, 101, 112, 113]
    # The masked weeks add no change; the others are still 10 each, so the range is the same.
    assert result.periods[0].high == Decimal("122.816")


def test_seasonal_naive_fails_when_no_year_was_observed() -> None:
    result = run("seasonal_naive", yearly((1, None), (53, None)))
    assert result.status is ForecastStatus.FAILED
    assert result.periods == ()
    assert "stockout week in every past year" in result.message
    # A masked week outside the horizon does not matter.
    assert run("seasonal_naive", yearly((9, None), (61, None))).status is ForecastStatus.OK


# --- seasonal ETS ----------------------------------------------------------------------------


def wave(weeks: int, size: float = 0.6, growth: float = 0) -> list[int | None]:
    """A mean of 1,000 with one wave per calendar year that peaks in week 0."""
    angle = 2 * math.pi * 7 / 365.25
    return [round(1000 * (1 + size * math.cos(angle * w)) + growth * w) for w in range(weeks)]


def test_seasonal_ets_follows_the_season_after_its_last_turn() -> None:
    values = wave(140)
    expected = [value for value in values[130:] if value is not None]
    assert medians(run("seasonal_ets", values[:130], 10)) == pytest.approx(expected, rel=0.03)
    # Without yearly terms the turn at the end of the history is not seen.
    assert medians(run("auto_ets", values[:130], 10)) != pytest.approx(expected, rel=0.1)


def test_seasonal_ets_keeps_the_season_in_place_around_masked_weeks() -> None:
    values = wave(140)
    expected = [value for value in values[130:] if value is not None]
    for week in (*range(20, 32), 70, 71, 72, 128, 129):
        values[week] = None
    assert medians(run("seasonal_ets", values[:130], 10)) == pytest.approx(expected, rel=0.03)


def test_seasonal_ets_does_not_take_growth_for_a_season() -> None:
    grown = [1000 + 10 * w for w in range(120)]
    assert run("seasonal_ets", grown).periods == run("auto_ets", grown).periods


def test_seasonal_ets_without_a_pattern_is_ets() -> None:
    for values in ([12, 15, 11, 14, 9] * 22, [5] * 104, [None] * 3 + [0] * 101):
        assert run("seasonal_ets", values).periods == run("auto_ets", values).periods


def test_the_range_of_seasonal_ets_is_wider_in_the_high_season() -> None:
    noisy = [v + (-1) ** w * v // 10 for w, v in enumerate(wave(104)) if v is not None]
    periods = run("seasonal_ets", noisy, 26).periods
    assert periods[1].high - periods[1].low > 2 * (periods[25].high - periods[25].low)


def test_seasonal_ets_stays_valid_in_a_season_without_sales() -> None:
    dead = [max(0, v - 900) for v in wave(130, 0.9) if v is not None]
    assert run("seasonal_ets", dead, 30).status is ForecastStatus.OK


def test_seasonal_ets_needs_observed_weeks_from_a_whole_year() -> None:
    assert run("seasonal_ets", wave(53)).status is ForecastStatus.OK
    result = run("seasonal_ets", wave(52))
    assert result.status is ForecastStatus.FAILED and "a year" in result.message


# --- intermittent demand ---------------------------------------------------------------------


@pytest.mark.parametrize("model", INTERMITTENT)
def test_intermittent_quantiles_follow_the_skew_of_the_demand(model: str) -> None:
    # Three of four weeks sell nothing, so the median is near zero although the mean is 2.
    result = run(model, [8, 0, 0, 0] * 26)
    assert all(p.low <= p.median < 1 for p in result.periods)
    assert all(7 <= p.high <= 9 for p in result.periods)


@pytest.mark.parametrize("model", INTERMITTENT)
def test_constant_demand_has_no_range(model: str) -> None:
    periods = run(model, [5] * 30).periods
    assert {(p.low, p.median, p.high) for p in periods} == {(Decimal(5),) * 3}


def test_croston_point_forecast_is_size_over_interval() -> None:
    # A demand of 6 every second week, the first in week 1: size 6, interval 2, so a rate of 3.
    # The errors are +3 and -3 in turn. The range is the rate plus their quantiles: 0 to 6.
    (period,) = run("croston", [0, 6] * 20, 1).periods
    assert (period.low, period.median, period.high) == (Decimal(0), Decimal(3), Decimal(6))


def test_the_range_uses_only_the_last_error_weeks() -> None:
    request = ForecastRequest(series([0, 40] * 20 + [5] * 60), 2)
    (short,), (long,) = (
        registry.create("tsb", error_weeks=weeks).forecast([request]) for weeks in (10, 90)
    )
    assert short.parameters["error_weeks"] == 10
    assert short.periods[0].high < long.periods[0].high


@pytest.mark.parametrize(
    ("model", "parameters"),
    [
        ("croston", {"error_weeks": 0}),
        ("croston", {"error_weeks": True}),
        ("tsb", {"alpha_d": 0.0}),
        ("tsb", {"alpha_p": 1.5}),
    ],
)
def test_bad_parameters_are_refused(model: str, parameters: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must be"):
        registry.create(model, **parameters)


# --- covariates ------------------------------------------------------------------------------


def test_arima_learns_the_effect_of_a_covariate_around_masked_weeks() -> None:
    promotion = [week % 5 == 0 for week in range(80)]
    values: list[int | None] = [30 if p else 10 + w % 2 for w, p in enumerate(promotion)]
    values[33] = values[40] = values[78] = values[79] = None
    covariate = Covariate("promotion", tuple(map(float, promotion)), (0.0, 1.0, 0.0))
    first, second, third = medians(run("auto_arima", values, 3, covariates=(covariate,)))
    assert first == pytest.approx(10.5, abs=1)
    assert second == pytest.approx(30, abs=1)
    assert third == pytest.approx(10.5, abs=1)


def test_a_covariate_that_never_changed_is_left_out() -> None:
    values = [12, 15, 11, 14, 9] * 12
    covariate = Covariate("holiday", (0.0,) * 60, (1.0,) * 4)
    assert run("auto_arima", values, covariates=(covariate,)) == run("auto_arima", values)


# --- failures are explicit -------------------------------------------------------------------


def test_a_series_that_the_library_refuses_fails_alone() -> None:
    values = [12, 15, 11, 14, 9] * 12
    same = tuple(Covariate(n, (0.0, 1.0) * 30, (1.0,) * 4) for n in ("a", "b"))
    good = ForecastRequest(series(values), 4)
    bad = ForecastRequest(series(values), 4, covariates=same)
    first, second, third = registry.create("auto_arima").forecast([good, bad, good])
    assert first.status is third.status is ForecastStatus.OK
    assert second.status is ForecastStatus.FAILED
    assert "rank deficient" in second.message


def test_a_missing_library_is_not_a_failure_of_one_series(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "statsforecast.models", None)
    with pytest.raises(ImportError):
        run("naive", [4, 5, 6])


def test_listing_the_models_does_not_load_the_library() -> None:
    code = (
        "import sys; from engine.forecasting import registry; registry.names(); "
        "sys.exit('statsforecast' in sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed command
