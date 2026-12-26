"""Celery tasks of the import. The work and its statuses are in services.py.

A task returns the status its job ended in. An unexpected error marks the job failed first and is
then raised as `ImportCrashed`, so that Celery records a failed task too. The original exception
is not chained: its message can quote the customer's data.
"""

from __future__ import annotations

from celery import shared_task
from tenants.context import tenant_context
from tenants.models import Tenant
from tenants.tasks import TenantTask

from . import services

SOFT_LIMIT_SECONDS = 20 * 60  # raises inside the task, which then ends in `failed`
HARD_LIMIT_SECONDS = 25 * 60  # kills the worker process; the sweep then fails the job


class ImportCrashed(RuntimeError):
    """Carries only the class name of the cause."""


@shared_task(
    name="imports.check",
    base=TenantTask,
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
    base=TenantTask,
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
    """Every tenant: end silent jobs and drop unused files. To be scheduled (infra)."""
    changed = 0
    for tenant in Tenant.objects.order_by("pk"):
        with tenant_context(tenant):
            changed += services.sweep()
    return changed
