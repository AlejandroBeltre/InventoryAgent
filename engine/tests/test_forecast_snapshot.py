from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from engine.forecasting import (
    Covariate,
    ForecastRequest,
    QuantileLevels,
    dump_inputs,
    dump_result,
    load_periods,
    load_request,
    registry,
)
from engine.stockouts import RecordedPeriod, SeriesKey, SkuStockHistory, StockCount
from engine.weekly import SaleEntry, SkuHistory, WeeklySeries, WeekState, build_weekly_series

START = date(2026, 1, 5)


def series(*, contradicting: bool = False) -> WeeklySeries:
    """Every week state, a fraction, a warning and, if asked, an error."""
    sales = [SaleEntry(START + timedelta(days=7 * i), Decimal("2.125")) for i in range(10)]
    counts = [StockCount(START + timedelta(days=21 + 7 * i), 5) for i in range(6)]
    if contradicting:
        counts.append(StockCount(counts[0].as_of_date, 9))
    out = [RecordedPeriod(START + timedelta(days=36), START + timedelta(days=38))]
    stock = SkuStockHistory(SeriesKey("7", "1"), counts, recorded_periods=out)
    return build_weekly_series(SkuHistory(stock, sales), as_of=START + timedelta(days=64))


def reload(request: ForecastRequest) -> ForecastRequest:
    return load_request(
        json.loads(json.dumps(dump_inputs(request))),
        key=request.series.key,
        data_cutoff=request.series.as_of,
        horizon_weeks=request.horizon_weeks,
        levels=request.levels,
    )


@pytest.mark.parametrize("contradicting", [False, True])
def test_a_request_survives_json_unchanged(contradicting: bool) -> None:
    history = series(contradicting=contradicting)
    assert history.warnings and bool(history.errors) is contradicting
    if not contradicting:
        assert {w.state for w in history.weeks} == set(WeekState)
    past = tuple(0.1 * i for i in range(len(history.weeks)))
    covariate = Covariate("rate", past, (1e22, 1 / 3, 0.0))
    guess = Covariate("guess", past, (0.0, 0.0, 0.0), group="rate", known_ahead=False)
    request = ForecastRequest(history, 3, QuantileLevels(0.05, 0.975), (covariate, guess))
    assert reload(request) == request


def test_a_series_without_weeks_survives() -> None:
    empty = replace(series(), weeks=())
    request = ForecastRequest(empty, 2)
    assert reload(request) == request


def test_the_reloaded_request_gives_the_same_forecast() -> None:
    model = registry.create("naive_baseline")
    request = ForecastRequest(series(), 4)
    assert model.forecast([reload(request)]) == model.forecast([request])


def test_the_numbers_survive_json_unchanged() -> None:
    (result,) = registry.create("naive_baseline").forecast([ForecastRequest(series(), 4)])
    stored = json.loads(json.dumps(dump_result(result)))
    assert len(result.periods) == 4 and load_periods(stored["periods"]) == result.periods
    assert (stored["model_name"], stored["status"]) == ("naive_baseline", "OK")


def test_what_cannot_be_stored_or_read_is_refused() -> None:
    history = series()
    holes = replace(history, weeks=history.weeks[:2] + history.weeks[3:])
    with pytest.raises(ValueError, match="not consecutive"):
        dump_inputs(ForecastRequest(holes, 2))
    inputs = dump_inputs(ForecastRequest(history, 2)) | {"format": 99}
    with pytest.raises(ValueError, match="unknown format"):
        load_request(
            inputs,
            key=history.key,
            data_cutoff=history.as_of,
            horizon_weeks=2,
            levels=QuantileLevels(),
        )
