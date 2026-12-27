"""Celery tasks of the forecast run. The work and its statuses are in runs.py."""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings
from tenants.context import tenant_context
from tenants.models import Tenant
from tenants.tasks import TenantTask

from . import runs

logger = logging.getLogger(__name__)


class RunCrashed(RuntimeError):
    """Carries only the class name of the cause: Celery logs the message of what a task raises, and
    the original one can quote the client's data."""


class SweepFailed(RuntimeError):
    """Some tenants could not be swept. The log names them."""


# The job ends itself after FORECAST_RUN_MAX_MINUTES, between two batches. This limit is for a
# single step that never ends: it kills the process, and the sweep then fails the run. There is no
# soft limit, because its exception would be taken for the failure of one item.
@shared_task(
    name="forecasts.run",
    base=TenantTask,
    time_limit=(settings.FORECAST_RUN_MAX_MINUTES + 15) * 60,
)
def run_forecasts(run_id: int) -> str:
    try:
        return runs.execute(run_id)
    except Exception as exc:
        raise RunCrashed(type(exc).__name__) from None


@shared_task(name="forecasts.sweep")
def sweep_forecast_runs() -> int:
    """Every tenant, every hour: fail the runs that lost their worker."""
    changed = 0
    failed = 0
    for tenant in Tenant.objects.order_by("pk"):
        try:
            with tenant_context(tenant):
                changed += runs.sweep()
        except Exception as exc:  # the other tenants still get their sweep
            failed += 1
            logger.error("forecast sweep of tenant %s failed: %s", tenant.pk, type(exc).__name__)
    if failed:
        raise SweepFailed(f"{failed} tenants")
    return changed
