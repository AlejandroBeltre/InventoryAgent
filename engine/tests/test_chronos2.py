"""Chronos-2 (S3-04). A stand-in for the loaded model tests everything around it.

The tests marked `chronos2_weights`, and the contract tests of every model, run on the real one.
"""

from __future__ import annotations

import math
import random
import sys
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal

import pytest

from engine.forecasting import (
    Covariate,
    ForecastRequest,
    ForecastResult,
    ForecastStatus,
    QuantileLevels,
)
from engine.forecasting.models import chronos2
from engine.forecasting.models.chronos2 import (
    WEIGHTS_REVISION,
    Chronos2,
    Chronos2UnavailableError,
    ModelInput,
)
from engine.stockouts import SeriesKey, Status
from engine.weekly import WeekBucket, WeeklySeries, WeekState

MONDAY = date(2026, 1, 5)
DEFAULT_LEVELS = QuantileLevels()


def request(
    values: Sequence[int | None],
    horizon: int = 2,
    covariates: tuple[Covariate, ...] = (),
    levels: QuantileLevels = DEFAULT_LEVELS,
) -> ForecastRequest:
    weeks = tuple(
        WeekBucket(
            MONDAY + timedelta(days=7 * i),
            Decimal(1 if value is None else value),
            WeekState.STOCKOUT if value is None else WeekState.OBSERVED,
        )
        for i, value in enumerate(values)
    )
    cutoff = MONDAY + timedelta(days=7 * len(values) - 1)
    series = WeeklySeries(SeriesKey("sku", "loc"), Status.OK, Status.OK, cutoff, weeks)
    return ForecastRequest(series, horizon, levels, covariates)


class FakePipeline:
    """Answers every week with `week`, plus the first demand of the series."""

    levels = (0.1, 0.5, 0.9)

    def __init__(self, week: Sequence[float] = (1.0, 2.0, 3.0)) -> None:
        self.week = week
        self.calls: list[tuple[list[ModelInput], int]] = []

    def predict(self, inputs: Sequence[ModelInput], horizon: int) -> list[list[list[float]]]:
        self.calls.append((list(inputs), horizon))
        return [[[v + i.demand[0] for v in self.week]] * horizon for i in inputs]


@pytest.fixture(autouse=True)
def nothing_loaded(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("chronos2_weights") is None:
        monkeypatch.setattr(chronos2, "_loaded", {})
        monkeypatch.setattr(Chronos2, "libraries", ())  # they may not be installed


def use(monkeypatch: pytest.MonkeyPatch, pipeline: FakePipeline) -> FakePipeline:
    monkeypatch.setitem(chronos2._loaded, WEIGHTS_REVISION, pipeline)
    return pipeline


def first_week(result: ForecastResult) -> tuple[Decimal, Decimal, Decimal]:
    assert result.status is ForecastStatus.OK, result.message
    return result.periods[0].low, result.periods[0].median, result.periods[0].high


def test_series_are_computed_together_and_answered_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = use(monkeypatch, FakePipeline())
    holiday = Covariate("holiday", (0.0, 1.0), (0.0, 1.0))
    price = Covariate("price", (5.0, 6.0), (7.0, 8.0))
    results = Chronos2().forecast(
        [
            request([10, 1]),
            request([20, 1], covariates=(price, holiday)),
            request([30, 1], horizon=3),
            request([40, 1, 2]),
            request([50, 1], covariates=(holiday, price)),
        ]
    )
    assert [r.periods[0].median for r in results] == [12, 22, 32, 42, 52]
    # One call per horizon and set of covariates, whatever the order they were given in.
    assert [(len(inputs), horizon) for inputs, horizon in fake.calls] == [(2, 2), (2, 2), (1, 3)]
    with_covariates = fake.calls[1][0][1]
    assert with_covariates.past == {"holiday": (0.0, 1.0), "price": (5.0, 6.0)}
    assert with_covariates.future == {"holiday": (0.0, 1.0), "price": (7.0, 8.0)}


def test_stockout_weeks_reach_the_model_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = use(monkeypatch, FakePipeline())
    Chronos2().forecast([request([4, None, 6, None])])
    demand = fake.calls[0][0][0].demand
    assert (demand[0], demand[2]) == (4.0, 6.0)
    assert math.isnan(demand[1]) and math.isnan(demand[3])


def test_levels_between_those_of_the_model_are_interpolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, FakePipeline((0.0, 4.0, 8.0)))
    (result,) = Chronos2().forecast([request([0, 1], levels=QuantileLevels(0.2, 0.8))])
    assert first_week(result) == (Decimal("1.000"), Decimal("4.000"), Decimal("7.000"))


def test_crossed_and_negative_quantiles(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, FakePipeline((3.0, -2.0, 1.0)))
    (result,) = Chronos2().forecast([request([0, 1])])
    assert first_week(result) == (Decimal(0), Decimal(1), Decimal(3))


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_a_value_that_is_not_finite_fails_that_series_only(
    monkeypatch: pytest.MonkeyPatch, bad: float
) -> None:
    class Broken(FakePipeline):
        def predict(self, inputs: Sequence[ModelInput], horizon: int) -> list[list[list[float]]]:
            answers = super().predict(inputs, horizon)
            return [[[1.0, bad, 3.0]] * horizon, *answers[1:]]

    use(monkeypatch, Broken())
    failed, fine = Chronos2().forecast([request([1, 1]), request([1, 1])])
    assert failed.status is ForecastStatus.FAILED
    assert failed.periods == () and "finite" in failed.message
    assert fine.status is ForecastStatus.OK


def test_an_error_while_computing_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(FakePipeline):
        def predict(self, inputs: Sequence[ModelInput], horizon: int) -> list[list[list[float]]]:
            raise RuntimeError("out of memory")

    use(monkeypatch, Broken())
    with pytest.raises(RuntimeError, match="out of memory"):
        Chronos2().forecast([request([1, 1])])


def test_what_the_model_cannot_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = use(monkeypatch, FakePipeline())
    with pytest.raises(ValueError, match="1024 weeks at most"):
        Chronos2().forecast([request([1, 1], horizon=1025)])
    for levels in (QuantileLevels(0.05, 0.9), QuantileLevels(0.1, 0.95)):
        with pytest.raises(ValueError, match="no quantiles outside"):
            Chronos2().forecast([request([1, 1], levels=levels)])
    assert fake.calls == []


def test_the_weights_are_loaded_once(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[str] = []

    def load(revision: str) -> FakePipeline:
        loads.append(revision)
        if len(loads) == 1:
            raise Chronos2UnavailableError("not there yet")
        return FakePipeline()

    monkeypatch.setattr(chronos2, "_LibraryPipeline", load)
    with pytest.raises(Chronos2UnavailableError):
        Chronos2().forecast([request([1, 1])])
    for _ in range(3):
        Chronos2().forecast([request([1, 1])])
    assert loads == [WEIGHTS_REVISION] * 2  # the failure was not remembered, the success was


def test_a_missing_library_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "chronos", None)
    with pytest.raises(Chronos2UnavailableError, match="chronos"):
        Chronos2().forecast([request([1, 1])])


@pytest.mark.chronos2_weights
def test_missing_weights_are_an_error() -> None:
    with pytest.raises(Chronos2UnavailableError, match="not on this machine"):
        Chronos2(revision="0" * 40).forecast([request([1, 1])])


@pytest.mark.chronos2_weights
def test_the_real_model_follows_a_plain_pattern() -> None:
    constant, seasonal = Chronos2().forecast(
        [request([20] * 60), request([10, 10, 10, 50] * 15, 4)]
    )
    assert 19 < constant.periods[0].median < 21
    medians = [p.median for p in seasonal.periods]
    assert max(medians) == medians[3] > 2 * max(medians[:3])


# Weeks with a promotion sell 40 instead of 10, without a rhythm that the history alone would show.
PROMOTION = tuple(float(random.Random(week).random() < 0.25) for week in range(156))  # noqa: S311
PROMOTED_DEMAND = [40 if promoted else 10 for promoted in PROMOTION]


@pytest.mark.chronos2_weights
def test_covariates_arrive_as_the_library_documents_them() -> None:
    """The same data through the library's own table interface gives the same numbers."""
    import pandas as pd

    covariates = (
        Covariate("promotion", PROMOTION, (0.0, 1.0, 1.0, 0.0)),
        Covariate("price", tuple(9.0 - p for p in PROMOTION), (9.0, 8.0, 8.0, 9.0)),
    )
    pipeline = chronos2.load_pipeline(WEIGHTS_REVISION)
    assert isinstance(pipeline, chronos2._LibraryPipeline)
    model_input = chronos2._model_input(request(PROMOTED_DEMAND, 4, covariates))
    (ours,) = pipeline.predict([model_input], 4)
    dates = pd.date_range(MONDAY, periods=160, freq="7D")
    past = {c.name: c.past for c in covariates}
    future = {c.name: c.future for c in covariates}
    table = pipeline._pipeline.predict_df(
        pd.DataFrame({"item_id": "a", "timestamp": dates[:156], "target": PROMOTED_DEMAND, **past}),
        future_df=pd.DataFrame({"item_id": "a", "timestamp": dates[156:], **future}),
        prediction_length=4,
        quantile_levels=list(pipeline.levels),
    )
    for index, level in enumerate(pipeline.levels):
        assert [week[index] for week in ours] == pytest.approx(list(table[str(level)]), rel=1e-4)


@pytest.mark.chronos2_weights
def test_the_real_model_uses_a_covariate() -> None:
    promotion = Covariate("promotion", PROMOTION, (0.0, 1.0, 0.0, 1.0))
    (result,) = Chronos2().forecast([request(PROMOTED_DEMAND, 4, (promotion,))])
    quiet, promoted, quiet_again, promoted_again = (p.median for p in result.periods)
    assert min(promoted, promoted_again) > 2 * max(quiet, quiet_again)
