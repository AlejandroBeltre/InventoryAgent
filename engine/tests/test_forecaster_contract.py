"""What every registered model must do. A new model is tested here without a change to this file."""

from __future__ import annotations

import ast
import inspect
import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from importlib import metadata

import pytest

from engine.forecasting import (
    Covariate,
    Forecaster,
    ForecastRequest,
    ForecastStatus,
    QuantileLevels,
    UnsupportedCovariatesError,
    registry,
)
from engine.stockouts import SeriesKey, SkuStockHistory, Status, StockCount
from engine.synthetic import MIN_DAYS, Archetype, SeriesSpec, simulate
from engine.weekly import (
    SaleEntry,
    SkuHistory,
    WeekBucket,
    WeeklySeries,
    WeekState,
    build_weekly_series,
)

MONDAY = date(2026, 1, 5)
HORIZON = 4


def series(values: Sequence[int | None], item: str = "sku1") -> WeeklySeries:
    """None is a stockout week, in which 1 was sold before the stock ran out."""
    weeks = tuple(
        WeekBucket(
            MONDAY + timedelta(days=7 * i),
            Decimal(1 if value is None else value),
            WeekState.STOCKOUT if value is None else WeekState.OBSERVED,
        )
        for i, value in enumerate(values)
    )
    cutoff = MONDAY + timedelta(days=7 * len(values) - 1)
    return WeeklySeries(SeriesKey(item, "loc1"), Status.OK, Status.OK, cutoff, weeks)


def synthetic(archetype: Archetype) -> WeeklySeries:
    mean = 0.3 if archetype is Archetype.INTERMITTENT else 12
    spec = SeriesSpec(archetype, mean, 7, Decimal(6), Decimal(6), inject_stockouts=True)
    history = simulate(spec, start=date(2024, 1, 1), days=MIN_DAYS, seed="1")
    counts = [StockCount(history.day(i), q) for i, q in enumerate(history.on_hand)]
    sales = [SaleEntry(history.day(i), q) for i, q in enumerate(history.sales) if q]
    stock = SkuStockHistory(SeriesKey(archetype.value, "loc1"), counts)
    return build_weekly_series(SkuHistory(stock, sales), as_of=history.day(MIN_DAYS - 1))


HISTORIES = {
    **{archetype.value: synthetic(archetype) for archetype in Archetype},
    "zeros": series([3] + [0] * 60),
    "constant": series([5] * 60),
    "ends in a stockout": series([5, 7, 6, 8] * 15 + [None, None]),
}


@pytest.fixture(params=registry.names())
def model(request: pytest.FixtureRequest) -> Forecaster:
    return registry.create(request.param)


@pytest.mark.parametrize("history", HISTORIES.values(), ids=HISTORIES.keys())
def test_every_week_of_the_horizon_has_ordered_quantiles(
    model: Forecaster, history: WeeklySeries
) -> None:
    (result,) = model.forecast([ForecastRequest(history, HORIZON)])
    assert result.status is ForecastStatus.OK, result.message
    last = history.weeks[-1].week_start
    assert [p.week_start for p in result.periods] == [
        last + timedelta(days=7 * step) for step in range(1, HORIZON + 1)
    ]
    for p in result.periods:
        assert 0 <= p.low <= p.median <= p.high
        assert all(q.as_tuple().exponent == -3 for q in (p.low, p.median, p.high))


def test_the_result_says_how_it_was_made(model: Forecaster) -> None:
    history = HISTORIES["steady"]
    levels = QuantileLevels(0.05, 0.95)
    (result,) = model.forecast([ForecastRequest(history, HORIZON, levels)])
    assert (result.key, result.model) == (history.key, model.name)
    assert (result.data_cutoff, result.levels) == (history.as_of, levels)
    assert registry.create(result.model, **result.parameters).parameters == result.parameters
    assert json.loads(json.dumps(dict(result.parameters))) == result.parameters


def test_the_libraries_behind_the_numbers_are_declared(model: Forecaster) -> None:
    source = inspect.getsource(inspect.getmodule(type(model)) or type(model))
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module.split(".")[0])
    distributions = metadata.packages_distributions()
    for package in imported - sys.stdlib_module_names - {"engine"}:
        assert set(distributions[package]) & set(model.libraries), f"{package} is not declared"
    (result,) = model.forecast([ForecastRequest(HISTORIES["steady"], HORIZON)])
    assert set(result.library_versions) == {"python", "inventory-engine", *model.libraries}


def test_the_same_request_gives_the_same_result(model: Forecaster) -> None:
    requests = [ForecastRequest(h, HORIZON) for h in HISTORIES.values()]
    assert model.forecast(requests) == registry.create(model.name).forecast(requests)


def test_a_batch_gives_each_series_its_own_result_in_order(model: Forecaster) -> None:
    requests = [ForecastRequest(h, HORIZON) for h in HISTORIES.values()]
    requests.insert(1, ForecastRequest(series([]), HORIZON))
    batch = model.forecast(requests)
    assert batch[1].status is ForecastStatus.INSUFFICIENT_DATA
    alone = tuple(model.forecast([r])[0] for r in requests)
    if model.batch_invariant:
        assert batch == alone
    for a, b in zip(batch, alone, strict=True):
        assert replace(a, periods=()) == replace(b, periods=())
        assert [p.week_start for p in a.periods] == [p.week_start for p in b.periods]
        for p, q in zip(a.periods, b.periods, strict=True):
            for x, y in ((p.low, q.low), (p.median, q.median), (p.high, q.high)):
                assert float(x) == pytest.approx(float(y), rel=1e-5, abs=0.0011)
    assert model.forecast([]) == ()


def test_wider_levels_never_give_a_narrower_range(model: Forecaster) -> None:
    history = HISTORIES["steady"]
    narrow, wide = model.forecast(
        [
            ForecastRequest(history, HORIZON, QuantileLevels(0.2, 0.8)),
            ForecastRequest(history, HORIZON, QuantileLevels(0.05, 0.95)),
        ]
    )
    for n, w in zip(narrow.periods, wide.periods, strict=True):
        assert w.low <= n.low and n.high <= w.high


def test_sales_of_a_stockout_week_do_not_reach_the_model(model: Forecaster) -> None:
    history = series([5, 7, None, 8] * 15)
    changed = replace(
        history,
        weeks=tuple(
            replace(w, sold=Decimal(900)) if w.state is WeekState.STOCKOUT else w
            for w in history.weeks
        ),
    )
    a, b = (model.forecast([ForecastRequest(h, HORIZON)]) for h in (history, changed))
    assert a == b


def test_too_few_observed_weeks_give_no_forecast(model: Forecaster) -> None:
    short = series([4] * (model.min_observed_weeks - 1) + [None] * 30)
    (result,) = model.forecast([ForecastRequest(short, HORIZON)])
    assert result.status is ForecastStatus.INSUFFICIENT_DATA
    assert result.periods == () and result.message


def test_a_series_marked_insufficient_gives_no_forecast(model: Forecaster) -> None:
    bad = replace(HISTORIES["steady"], status=Status.INSUFFICIENT_DATA)
    (result,) = model.forecast([ForecastRequest(bad, HORIZON)])
    assert result.status is ForecastStatus.INSUFFICIENT_DATA
    assert result.periods == () and result.message


def test_contradicting_stock_records_are_left_to_the_tier_gate(model: Forecaster) -> None:
    history = HISTORIES["steady"]
    marked = replace(history, status=Status.INCONSISTENT)
    assert model.forecast([ForecastRequest(marked, HORIZON)]) == model.forecast(
        [ForecastRequest(history, HORIZON)]
    )


def test_covariates_are_used_or_refused(model: Forecaster) -> None:
    history = HISTORIES["steady"]
    covariate = Covariate("holiday", (0.0,) * len(history.weeks), (1.0,) * HORIZON)
    request = ForecastRequest(history, HORIZON, covariates=(covariate,))
    if model.supports_covariates:
        assert model.forecast([request])[0].status is ForecastStatus.OK
    else:
        with pytest.raises(UnsupportedCovariatesError):
            model.forecast([request])
