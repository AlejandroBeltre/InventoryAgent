"""Save engine backtests and read them back (FR-C3, AC-6).

`save_backtests` is the only place that creates `Backtest` rows. A forecast run makes them in
`batches.py` and saves them with the forecasts that they decided (`services.save_forecasts`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Any

from audit.services import record_event
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction

from engine.backtest import (
    Accuracy,
    BacktestConfig,
    BacktestResult,
    BacktestStatus,
    MissedOrigin,
    ModelBacktest,
)
from engine.forecasting import ForecastRequest, ForecastStatus, QuantileLevels, dump_inputs

from .keys import series_key
from .models import Backtest

BATCH = 500  # rows per insert and per audit event; the ids of a batch fit in one event


def save_backtests(
    requests: Sequence[ForecastRequest],
    results: Sequence[BacktestResult],
    *,
    actor: AbstractBaseUser | None = None,
) -> list[Backtest]:
    """Store the result of every request in the current tenant, or none. Rows are in that order."""
    rows = [_row(*pair) for pair in zip(requests, results, strict=True)]
    # The insert key-shares the items; one order for every writer (accounts/locking.py).
    ordered = sorted(rows, key=lambda row: (row.item_id, row.location_id))
    with transaction.atomic():
        for start in range(0, len(ordered), BATCH):
            saved = Backtest.objects.bulk_create(ordered[start : start + BATCH])
            record_event(
                event_type="backtest.created",
                actor=actor,
                payload={
                    "count": len(saved),
                    "statuses": dict(Counter(str(row.status) for row in saved)),
                    "ids": [row.pk for row in saved],
                },
            )
    return rows


def _row(request: ForecastRequest, result: BacktestResult) -> Backtest:
    series = request.series
    asked = (series.key, series.as_of, request.horizon_weeks, request.levels)
    if asked != (result.key, result.data_cutoff, result.horizon_weeks, result.levels):
        raise ValueError(f"{series.key}: the request and the backtest do not match")
    return Backtest(
        item_id=int(result.key.item),
        location_id=int(result.key.location),
        data_cutoff=result.data_cutoff,
        status=result.status.value,
        message=result.message,
        horizon_weeks=result.horizon_weeks,
        low_level=result.levels.low,
        high_level=result.levels.high,
        config=asdict(result.config),
        origins=[origin.isoformat() for origin in result.origins],
        scale=result.scale,
        results=[_dump_model(model) for model in result.models],
        inputs=dump_inputs(request),
    )


def stored_backtest(row: Backtest) -> BacktestResult:
    """The result as the engine gave it."""
    return BacktestResult(
        key=series_key(row.item_id, row.location_id),
        status=BacktestStatus(row.status),
        data_cutoff=row.data_cutoff,
        horizon_weeks=row.horizon_weeks,
        levels=QuantileLevels(row.low_level, row.high_level),
        config=BacktestConfig(**row.config),
        origins=tuple(date.fromisoformat(origin) for origin in row.origins),
        scale=row.scale,
        models=tuple(_load_model(model) for model in row.results),
        message=row.message,
    )


def _dump_accuracy(accuracy: Accuracy | None) -> dict[str, Any] | None:
    """Decimals as strings, so that they stay exact."""
    if accuracy is None:
        return None
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(accuracy).items()}


def _load_accuracy(stored: Mapping[str, Any] | None) -> Accuracy | None:
    if stored is None:
        return None
    values: dict[str, Any] = {k: Decimal(v) if isinstance(v, str) else v for k, v in stored.items()}
    return Accuracy(**values)


def _dump_model(model: ModelBacktest) -> dict[str, Any]:
    return {
        "name": model.name,
        "parameters": dict(model.parameters),
        "library_versions": dict(model.library_versions),
        "covariates": list(model.covariates),
        "status": model.status.value,
        "accuracy": _dump_accuracy(model.accuracy),
        "baseline": _dump_accuracy(model.baseline),
        "missed": [
            {"cutoff": m.cutoff.isoformat(), "status": m.status.value, "message": m.message}
            for m in model.missed
        ],
    }


def _load_model(stored: Mapping[str, Any]) -> ModelBacktest:
    return ModelBacktest(
        name=stored["name"],
        parameters=stored["parameters"],
        library_versions=stored["library_versions"],
        covariates=tuple(stored["covariates"]),
        status=BacktestStatus(stored["status"]),
        accuracy=_load_accuracy(stored["accuracy"]),
        baseline=_load_accuracy(stored["baseline"]),
        missed=tuple(
            MissedOrigin(date.fromisoformat(m["cutoff"]), ForecastStatus(m["status"]), m["message"])
            for m in stored["missed"]
        ),
    )
