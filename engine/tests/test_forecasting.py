from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from test_forecaster_contract import series

from engine.forecasting import (
    Covariate,
    Forecaster,
    ForecasterRegistry,
    ForecastRequest,
    ForecastStatus,
    ModelContractError,
    PeriodForecast,
    QuantileLevels,
    Quantiles,
    SeriesFailure,
    UnknownModelError,
    registry,
)


class Fixed(Forecaster):
    """Returns the answers that it was given."""

    name = "fixed"

    def __init__(self, *answers: Sequence[Quantiles] | SeriesFailure) -> None:
        self.answers = answers

    def _predict(
        self, requests: Sequence[ForecastRequest]
    ) -> Sequence[Sequence[Quantiles] | SeriesFailure]:
        return self.answers


ONE_WEEK = ForecastRequest(series([4, 5]), 1)


def numbers(p: PeriodForecast) -> tuple[Decimal, Decimal, Decimal]:
    return p.low, p.median, p.high


# --- the naive baseline, with outputs worked out by hand ------------------------------------


def naive(values: Sequence[int | None], horizon: int) -> list[tuple[Decimal, Decimal, Decimal]]:
    request = ForecastRequest(series(values), horizon)
    (result,) = registry.create("naive_baseline").forecast([request])
    assert result.status is ForecastStatus.OK
    return [numbers(p) for p in result.periods]


def test_naive_range_grows_with_the_square_root_of_the_distance() -> None:
    # Changes +2, -2: variance 4 a week, so sigma is 2 and then 4. The 90% point is 1.28155 sigma.
    result = naive([10, 12, 10], 4)
    assert result[0] == (Decimal("7.437"), Decimal("10.000"), Decimal("12.563"))
    assert result[3] == (Decimal("4.874"), Decimal("10.000"), Decimal("15.126"))


def test_naive_counts_masked_weeks_as_distance() -> None:
    # A change of 4 over 4 weeks is again a variance of 4 a week.
    assert naive([10, None, None, None, 14], 1)[0][2] == Decimal("16.563")
    # Three masked weeks at the end: the next week is 4 weeks away.
    assert naive([10, 12, 10, None, None, None], 1) == naive([10, 12, 10], 4)[3:]


def test_naive_is_never_negative() -> None:
    assert naive([9, 0], 1)[0][:2] == (Decimal(0), Decimal(0))


def test_a_forecast_counts_the_weeks_that_are_already_over() -> None:
    known = series([4, 5, 6])
    last = known.weeks[-1].week_start
    for days, missing in ((6, 0), (12, 0), (13, 1), (20, 2)):  # 6 and 13 are Sundays
        request = ForecastRequest(replace(known, as_of=last + timedelta(days=days)), 4)
        (result,) = registry.create("naive_baseline").forecast([request])
        assert result.missing_weeks == missing
        assert result.periods[0].week_start == last + timedelta(days=7)


# --- what the base class refuses -------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        Quantiles(-0.001, 1, 2),
        Quantiles(2, 1, 3),
        Quantiles(0, 2, 1),
        Quantiles(0, float("nan"), 1),
        Quantiles(0, 1, float("inf")),
    ],
)
def test_invalid_quantiles_are_refused_and_not_corrected(bad: Quantiles) -> None:
    with pytest.raises(ModelContractError, match="invalid quantiles"):
        Fixed([bad]).forecast([ONE_WEEK])


def test_a_wrong_number_of_weeks_or_answers_is_refused() -> None:
    q = Quantiles(0, 1, 2)
    with pytest.raises(ModelContractError, match="2 weeks instead of 1"):
        Fixed([q, q]).forecast([ONE_WEEK])
    with pytest.raises(ModelContractError, match="1 answers to 2 requests"):
        Fixed([q]).forecast([ONE_WEEK, ONE_WEEK])


def test_a_failed_series_is_explicit_and_leaves_the_others_alone() -> None:
    model = Fixed(SeriesFailure("did not converge"), [Quantiles(0, 1, 2)])
    failed, ok = model.forecast([ONE_WEEK, ONE_WEEK])
    assert (failed.status, failed.message) == (ForecastStatus.FAILED, "did not converge")
    assert failed.periods == ()
    assert ok.status is ForecastStatus.OK


def test_an_exception_in_a_model_is_not_swallowed() -> None:
    class Broken(Fixed):
        def _predict(self, requests: Sequence[ForecastRequest]) -> Any:
            raise MemoryError("out of memory")

    with pytest.raises(MemoryError):
        Broken().forecast([ONE_WEEK])


@pytest.mark.parametrize("levels", [(0, 0.9), (0.5, 0.9), (0.1, 0.5), (0.1, 1), (0.9, 0.1)])
def test_impossible_levels_are_refused(levels: tuple[float, float]) -> None:
    with pytest.raises(ValueError):
        QuantileLevels(*levels)


def test_a_request_must_fit_its_series() -> None:
    history = series([4, 5])
    with pytest.raises(ValueError):
        ForecastRequest(history, 0)
    for covariates in (
        (Covariate("x", (1.0,), (1.0,)),),
        (Covariate("x", (1.0, 1.0), ()),),
        (Covariate("x", (1.0, 1.0), (1.0,)),) * 2,
    ):
        with pytest.raises(ValueError):
            ForecastRequest(history, 1, covariates=covariates)
    with pytest.raises(ValueError):
        Covariate("x", (float("nan"),), ())


# --- the registry ----------------------------------------------------------------------------


def test_a_model_is_added_with_the_decorator_alone() -> None:
    own = ForecasterRegistry()
    own.register(Fixed)
    assert own.names() == ("fixed",)
    assert isinstance(own.create("fixed"), Fixed)
    with pytest.raises(ValueError, match="already registered"):
        own.register(Fixed)


def test_a_model_needs_a_name() -> None:
    class Nameless(Forecaster):
        def _predict(self, requests: Sequence[ForecastRequest]) -> Any:
            return []

    with pytest.raises(ValueError, match="no model name"):
        ForecasterRegistry().register(Nameless)


def test_an_unknown_model_is_an_error_and_not_a_fallback() -> None:
    with pytest.raises(UnknownModelError, match="nope"):
        registry.create("nope")
    with pytest.raises(TypeError):
        registry.create("naive_baseline", window=3)


def test_the_models_package_is_found_by_itself() -> None:
    assert "naive_baseline" in registry.names()


def test_a_model_module_that_cannot_load_is_loud(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "dropped_models"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "broken.py").write_text("raise ImportError('missing library')")
    monkeypatch.syspath_prepend(tmp_path)
    own = ForecasterRegistry("dropped_models")
    for _ in range(2):  # every time, not only the first
        with pytest.raises(ImportError, match="missing library"):
            own.names()
    (package / "broken.py").unlink()
    assert own.names() == ()
