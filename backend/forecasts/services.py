"""Save engine forecasts and make them again (FR-C6).

`save_forecasts` is the only place that creates `Forecast` rows. `reproduce` runs the stored model
on the stored inputs and compares the numbers, so it also works after the client's records changed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from audit.services import record_event
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from tenants.context import get_current_tenant
from tenants.forecasters import create_forecaster

from engine.forecasting import (
    ForecastRequest,
    ForecastResult,
    ForecastStatus,
    QuantileLevels,
    dump_inputs,
    dump_result,
    load_periods,
    load_request,
)
from engine.stockouts import SeriesKey
from engine.tiers import TierResult
from engine.weekly import WeekBucket

from .models import Forecast, ForecastRun

BATCH = 500  # rows per insert and per audit event; the ids of a batch fit in one event


@dataclass(frozen=True)
class ForecastOutcome:
    """What the engine said about one item at one location. The key holds the primary keys.

    `request` and `result` are both given when the tier allows a forecast, and only then. A model
    that failed is a result too, with the status FAILED.
    """

    tier: TierResult
    request: ForecastRequest | None = None
    result: ForecastResult | None = None

    def __post_init__(self) -> None:
        gate, request, result = self.tier, self.request, self.result
        if request is None or result is None:
            if gate.can_forecast or request is not None or result is not None:
                raise ValueError(f"{gate.key}: tier {gate.tier} needs a request and its result")
            return
        if not gate.can_forecast:
            raise ValueError(f"{gate.key}: tier {gate.tier} allows no forecast")
        made_from = (request.series.key, request.series.as_of, request.levels)
        if made_from != (result.key, result.data_cutoff, result.levels) or made_from[:2] != (
            gate.key,
            gate.as_of,
        ):
            raise ValueError(f"{gate.key}: the tier, the request and the result do not match")
        if len(result.periods) != (
            request.horizon_weeks if result.status is ForecastStatus.OK else 0
        ):
            raise ValueError(f"{gate.key}: the result does not cover the horizon")


@dataclass(frozen=True)
class UntieredFailure:
    """An item whose data raised an error before it had a tier. Stored as FAILED."""

    key: SeriesKey
    as_of: date
    message: str


@dataclass(frozen=True)
class Reproduction:
    result: ForecastResult
    matches: bool  # the same status and exactly the same quantiles
    # Between two quantiles, in stock units. None if the status or the weeks differ.
    largest_difference: Decimal | None
    changed_libraries: tuple[str, ...]  # their version is not the stored one


def series_key(item_id: int, location_id: int) -> SeriesKey:
    """The key to build the engine's inputs with."""
    return SeriesKey(str(item_id), str(location_id))


def save_forecasts(
    outcomes: Sequence[ForecastOutcome | UntieredFailure],
    *,
    actor: AbstractBaseUser | None = None,
    run: ForecastRun | None = None,
) -> list[Forecast]:
    """Store every outcome in the current tenant, or none. Rows are in the order given."""
    rows = [_row(outcome) for outcome in outcomes]
    for row in rows:
        row.run = run
    # The insert key-shares the items; one order for every writer (accounts/locking.py).
    ordered = sorted(rows, key=lambda row: (row.item_id, row.location_id))
    with transaction.atomic():
        for start in range(0, len(ordered), BATCH):
            saved = Forecast.objects.bulk_create(ordered[start : start + BATCH])
            record_event(
                event_type="forecast.created",
                actor=actor,
                payload={
                    "count": len(saved),
                    "statuses": dict(Counter(str(row.status) for row in saved)),
                    "ids": [row.pk for row in saved],
                },
            )
    return rows


def _row(outcome: ForecastOutcome | UntieredFailure) -> Forecast:
    if isinstance(outcome, UntieredFailure):
        return Forecast(
            item_id=int(outcome.key.item),
            location_id=int(outcome.key.location),
            data_cutoff=outcome.as_of,
            tier=None,
            tier_status="",
            tier_reasons=[],
            tier_needs=[],
            status=ForecastStatus.FAILED.value,
            message=outcome.message,
        )
    gate, request, result = outcome.tier, outcome.request, outcome.result
    made: dict[str, Any] = {"status": ForecastStatus.INSUFFICIENT_DATA.value}
    if request is not None and result is not None:
        made = dump_result(result)
        made |= {"horizon_weeks": request.horizon_weeks, "inputs": dump_inputs(request)}
    return Forecast(
        item_id=int(gate.key.item),
        location_id=int(gate.key.location),
        data_cutoff=gate.as_of,
        tier=gate.tier.value,
        tier_status=gate.status.value,
        tier_reasons=[reason.value for reason in gate.reasons],
        tier_needs=[
            {"code": need.code.value, "have": need.have, "required": need.required}
            for need in gate.needs
        ],
        demoted_from=None if gate.demoted_from is None else gate.demoted_from.value,
        last_data_date=gate.last_data_date,
        **made,
    )


def _levels(forecast: Forecast) -> QuantileLevels:
    if forecast.low_level is None or forecast.high_level is None:
        why = "it failed" if forecast.tier is None else f"tier {forecast.tier} allows no forecast"
        raise ValueError(f"{forecast} has no numbers: {why}")
    return QuantileLevels(forecast.low_level, forecast.high_level)


def stored_result(forecast: Forecast) -> ForecastResult:
    """The result as the engine gave it. Raises ValueError without a model: at tier 0, or if
    the item failed before it had a tier."""
    return ForecastResult(
        key=series_key(forecast.item_id, forecast.location_id),
        status=ForecastStatus(forecast.status),
        model=forecast.model_name,
        parameters=forecast.parameters,
        library_versions=forecast.library_versions,
        data_cutoff=forecast.data_cutoff,
        levels=_levels(forecast),
        periods=load_periods(forecast.periods),
        message=forecast.message,
    )


def _stored_request(forecast: Forecast) -> ForecastRequest:
    return load_request(
        forecast.inputs,
        key=series_key(forecast.item_id, forecast.location_id),
        data_cutoff=forecast.data_cutoff,
        horizon_weeks=forecast.horizon_weeks or 0,  # never null with inputs; the database checks it
        levels=_levels(forecast),
    )


def stored_weeks(forecast: Forecast) -> tuple[WeekBucket, ...]:
    """The weekly sales the model saw. Empty when no model ran, because none were stored."""
    return _stored_request(forecast).series.weeks if forecast.inputs else ()


def reproduce(forecast: Forecast) -> Reproduction:
    """Make a stored forecast again from what is stored with it. Writes nothing.

    Raises ValueError without a model (see `stored_result`), UnknownModelError if the model no
    longer exists, and ModelNotEnabledError if it is switched off for the tenant now. Numbers that
    differ are reported in `matches`, never hidden; `changed_libraries` can explain them.

    The series runs alone here. A neural model can give slightly other numbers in another batch or
    on another processor, about 0.001, so read `largest_difference` before calling that a mismatch.
    """
    stored = stored_result(forecast)
    request = _stored_request(forecast)
    model = create_forecaster(get_current_tenant(), forecast.model_name, **stored.parameters)
    (result,) = model.forecast([request])
    difference = None
    if result.status is stored.status and [p.week_start for p in result.periods] == [
        p.week_start for p in stored.periods
    ]:
        pairs = zip(result.periods, stored.periods, strict=True)
        difference = max(
            (
                max(abs(a.low - b.low), abs(a.median - b.median), abs(a.high - b.high))
                for a, b in pairs
            ),
            default=Decimal(0),
        )
    names = {*stored.library_versions, *result.library_versions}
    return Reproduction(
        result=result,
        matches=(result.status, result.periods) == (stored.status, stored.periods),
        largest_difference=difference,
        changed_libraries=tuple(
            sorted(
                name
                for name in names
                if stored.library_versions.get(name) != result.library_versions.get(name)
            )
        ),
    )
