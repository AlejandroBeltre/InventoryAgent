"""The life of a forecast run (NFR-1): one job that forecasts every active item of a tenant.

    queued -> running -> succeeded    no item failed; some may lack data, which is not a failure
                      -> partial      some items failed and others got a forecast
                      -> failed       the job stopped, or items failed and none got a forecast

* Each item ends in one `Forecast` row of the run: with numbers, with INSUFFICIENT_DATA, or FAILED
  with a message. An exception on one item fails that item only.
* An exception outside the items (the database, a missing location) fails the run. The rows it had
  saved stay, because each is complete by itself; the counts of the run say how many there are.
* `failed` and `partial` raise an alert in the same transaction.
* Every change of status is conditional on the status before it, so a task that Celery delivers
  twice, or that wakes up after its run was given up, changes nothing.
"""

from __future__ import annotations

import logging
import time
import traceback
from datetime import timedelta
from typing import Any

from alerts.models import Code
from alerts.services import raise_alert
from audit.context import correlation_scope
from audit.services import record_event
from catalog.models import Item
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.utils import timezone
from history.services import DefaultLocationMissing, get_default_location
from policies.services import Policies, Source, load_policies
from tenants.context import get_current_tenant
from tenants.forecasters import create_forecaster
from tenants.models import Tenant

from engine.forecasting import ForecastRequest, ForecastStatus
from engine.tiers import assign_tier
from engine.weekly import PlanningHorizon, build_weekly_series

from .default_models import default_model
from .histories import ItemRecords, read_records
from .models import COMPLETED, WORKING, ForecastRun, RunError, RunStatus
from .services import ForecastOutcome, UntieredFailure, save_forecasts

logger = logging.getLogger(__name__)

BATCH = 50  # items read, forecast and saved together; the counts of the run move once per batch


class RunInProgress(Exception):
    """The tenant already has a run that is queued or running."""


class RunGone(Exception):
    """The run was given up while this worker was on it."""


def _event(run: ForecastRun, verb: str, actor: AbstractBaseUser | None, **payload: Any) -> None:
    record_event(event_type=f"forecast_run.{verb}", actor=actor, target=run, payload=payload)


def _scope(run: ForecastRun) -> Any:
    return correlation_scope(f"forecast-run-{run.pk}")


def _move(run: ForecastRun, allowed: tuple[RunStatus, ...], to: RunStatus, **changes: Any) -> bool:
    """Change the status if it is one of `allowed`. False when it is not (any more)."""
    runs = ForecastRun.objects.filter(pk=run.pk, status__in=allowed)
    return bool(runs.update(status=to, heartbeat_at=timezone.now(), **changes))


# ---- start --------------------------------------------------------------------------------------


def create_run(user: Any) -> ForecastRun:
    """A queued run up to yesterday, the last day that is over. The caller starts the task."""
    sweep()  # a run that lost its worker must not block a new one
    with transaction.atomic():
        # Requests of one tenant take turns, so that two cannot both find no run (accounts/locking).
        Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)
        if ForecastRun.objects.filter(status__in=WORKING).exists():
            raise RunInProgress
        now = timezone.now()
        run: ForecastRun = ForecastRun.objects.create(
            data_cutoff=now.date() - timedelta(days=1),
            review_period_days=load_policies().for_category(None).review_period_days.value,
            created_by=user,
            created_at=now,
            heartbeat_at=now,
        )
        with _scope(run):
            _event(run, "requested", user, data_cutoff=run.data_cutoff)
    return run


def latest_completed_run() -> ForecastRun | None:
    """The run whose tiers and forecasts are the current ones of the tenant, or None.

    A run that failed after it is not used: it can lack items. Its alert says that it failed.
    """
    run: ForecastRun | None = (
        ForecastRun.objects.filter(status__in=COMPLETED).order_by("-id").first()
    )
    return run


# ---- work ---------------------------------------------------------------------------------------


def execute(run_id: int) -> str:
    """Worker: forecast every active item. Returns the status that the run ended in."""
    run: ForecastRun = ForecastRun.objects.select_related("created_by").get(pk=run_id)
    if not _move(run, (RunStatus.QUEUED,), RunStatus.RUNNING, started_at=timezone.now()):
        return _status(run)
    with _scope(run):
        try:
            _forecast_all(run)
        except RunGone:
            pass
        except Exception as exc:
            _log(f"forecast run {run.pk}", exc)
            fail(run, RunError.RUN_FAILED)
            raise
    return _status(run)


def _forecast_all(run: ForecastRun) -> None:
    deadline = time.monotonic() + settings.FORECAST_RUN_MAX_MINUTES * 60
    try:
        location = get_default_location()
    except DefaultLocationMissing:
        fail(run, RunError.NO_DEFAULT_LOCATION)
        return
    items = Item.objects.filter(is_active=True).order_by("pk")
    if not _move(run, (RunStatus.RUNNING,), RunStatus.RUNNING, total_items=items.count()):
        raise RunGone
    counts = dict.fromkeys(ForecastStatus, 0)
    policies = load_policies()  # once, so that one run follows one set of settings
    last = 0
    while categories := dict(items.filter(pk__gt=last).values_list("pk", "category_id")[:BATCH]):
        ids = list(categories)
        if time.monotonic() > deadline:
            fail(run, RunError.TIMED_OUT)
            return
        records = read_records(ids, location_id=location.pk, cutoff=run.data_cutoff)
        outcomes = [
            _forecast_item(run, records[item_id], _review_period(run, policies, category_id))
            for item_id, category_id in categories.items()
        ]
        with transaction.atomic():
            rows = save_forecasts(outcomes, actor=run.created_by, run=run)
            for row in rows:
                counts[ForecastStatus(row.status)] += 1
            # Last, so that the lock on the run is short: the sweep waits for it.
            if not _move(run, (RunStatus.RUNNING,), RunStatus.RUNNING, **_count_fields(counts)):
                raise RunGone
        last = ids[-1]
    if not any(counts.values()):
        fail(run, RunError.NO_ACTIVE_ITEMS)
    elif counts[ForecastStatus.FAILED] and not counts[ForecastStatus.OK]:
        fail(run, RunError.NO_FORECASTS)
    else:
        _finish(run, counts)


def _count_fields(counts: dict[ForecastStatus, int]) -> dict[str, int]:
    return {
        "forecast_items": counts[ForecastStatus.OK],
        "insufficient_items": counts[ForecastStatus.INSUFFICIENT_DATA],
        "failed_items": counts[ForecastStatus.FAILED],
    }


def _review_period(run: ForecastRun, policies: Policies, category_id: int | None) -> int:
    """The category's own review period, else the one the run was started with."""
    period = policies.for_category(category_id).review_period_days
    return period.value if period.source is Source.CATEGORY else run.review_period_days


def _forecast_item(
    run: ForecastRun, records: ItemRecords, review_period_days: int
) -> ForecastOutcome | UntieredFailure:
    """The outcome of one item. Whatever its data or its model raises becomes a FAILED outcome."""
    key, cutoff = records.history.key, run.data_cutoff
    horizon = (
        None
        if records.lead_time_days is None
        else PlanningHorizon(records.lead_time_days, review_period_days)
    )
    try:
        series = build_weekly_series(records.history, as_of=cutoff)
        gate = assign_tier(records.history, series, purchases=records.purchases, horizon=horizon)
    except Exception as exc:
        _log(f"forecast run {run.pk}, item {key.item}, before the model", exc)
        return UntieredFailure(key, cutoff, type(exc).__name__)
    if horizon is None or not gate.can_forecast:
        return ForecastOutcome(gate)
    request = ForecastRequest(series, horizon.weeks)
    model = create_forecaster(get_current_tenant(), default_model(gate.tier, series))
    try:
        (result,) = model.forecast([request])
    except Exception as exc:
        _log(f"forecast run {run.pk}, item {key.item}, model {model.name}", exc)
        result = model.failed(request, type(exc).__name__)
    return ForecastOutcome(gate, request, result)


def _log(what: str, exc: Exception) -> None:
    """The type and the place, never the message: it can quote the client's data."""
    logger.error(
        "%s failed: %s\n%s",
        what,
        type(exc).__name__,
        "".join(traceback.format_tb(exc.__traceback__)),
    )


# ---- the endings --------------------------------------------------------------------------------


def _finish(run: ForecastRun, counts: dict[ForecastStatus, int]) -> None:
    failed, total = counts[ForecastStatus.FAILED], sum(counts.values())
    status = RunStatus.PARTIAL if failed else RunStatus.SUCCEEDED
    with transaction.atomic():
        # total_items again: items can be added or deactivated during the run.
        if not _move(
            run, (RunStatus.RUNNING,), status, total_items=total, finished_at=timezone.now()
        ):
            raise RunGone
        _event(run, "completed", run.created_by, status=status.value, **_count_fields(counts))
        if failed:
            raise_alert(Code.FORECAST_RUN_PARTIAL, run=run.pk, failed=failed, total=total)


def fail(run: ForecastRun, error: RunError) -> bool:
    """A working run -> failed, with its alert. False when the run had already ended."""
    with _scope(run), transaction.atomic():
        if not _move(run, WORKING, RunStatus.FAILED, error_code=error, finished_at=timezone.now()):
            return False
        _event(run, "failed", None, error_code=error.value)
        raise_alert(Code.FORECAST_RUN_FAILED, run=run.pk, reason=error.value)
    return True


def sweep() -> int:
    """For the current tenant: fail the runs whose worker went silent. Returns how many."""
    now = timezone.now()
    changed = 0
    for run in ForecastRun.objects.filter(status__in=WORKING):
        waiting = run.status == RunStatus.QUEUED
        minutes = (
            settings.FORECAST_WAITING_MINUTES if waiting else settings.FORECAST_STALLED_MINUTES
        )
        if now - run.heartbeat_at > timedelta(minutes=minutes):
            changed += fail(run, RunError.STALLED)
    return changed


def _status(run: ForecastRun) -> str:
    return str(ForecastRun.objects.values_list("status", flat=True).get(pk=run.pk))
