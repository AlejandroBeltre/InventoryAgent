"""Celery tasks of the import. The work and its statuses are in services.py.

A task returns the status its job ended in. An unexpected error marks the job failed first and is
then raised as `ImportCrashed`, so that Celery records a failed task too. The original exception
is not chained: its message can quote the customer's data.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from celery import shared_task
from tenants.context import tenant_context
from tenants.models import Tenant
from tenants.tasks import TenantTask

from . import services

logger = logging.getLogger(__name__)

SOFT_LIMIT_SECONDS = 20 * 60  # raises inside the task, which then ends in `failed`
HARD_LIMIT_SECONDS = 25 * 60  # kills the worker process; the sweep then fails the job


class ImportCrashed(RuntimeError):
    """Carries only the class name of the cause."""


class SweepFailed(RuntimeError):
    """Some tenants could not be swept. The log names them."""


class ImportTask(TenantTask):
    """Celery stops the whole worker when a task ends in a MemoryError, with every other import on
    it. A MemoryError that is left here means that there was no memory to handle the first one, so
    only this process ends, and Celery replaces it. The sweep then fails the job as `stalled`."""

    abstract = True

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super().__call__(*args, **kwargs)
        except MemoryError:
            os._exit(1)


@shared_task(
    name="imports.check",
    base=ImportTask,
    soft_time_limit=SOFT_LIMIT_SECONDS,
    time_limit=HARD_LIMIT_SECONDS,
)
def check_import(job_id: int) -> str:
    try:
        return services.run_check(job_id)
    except Exception as exc:
        raise ImportCrashed(type(exc).__name__) from None


@shared_task(
    name="imports.commit",
    base=ImportTask,
    soft_time_limit=SOFT_LIMIT_SECONDS,
    time_limit=HARD_LIMIT_SECONDS,
)
def commit_import(job_id: int) -> str:
    try:
        return services.run_commit(job_id)
    except Exception as exc:
        raise ImportCrashed(type(exc).__name__) from None


@shared_task(name="imports.sweep")
def sweep_imports() -> int:
    """Every tenant, every hour: end silent jobs, drop unused files, remove old details."""
    changed = 0
    failed = 0
    for tenant in Tenant.objects.order_by("pk"):
        try:
            with tenant_context(tenant):
                changed += services.sweep() + services.remove_details()
        except Exception as exc:  # the other tenants still get their sweep
            failed += 1
            logger.error("import sweep of tenant %s failed: %s", tenant.pk, type(exc).__name__)
    if failed:
        raise SweepFailed(f"{failed} tenants")
    return changed
