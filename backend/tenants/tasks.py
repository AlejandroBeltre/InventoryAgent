"""The Celery base task for work on one tenant's data (S1-05 review F6).

Nothing of a request's tenant carries over to a worker. A task with this base names its tenant in
the `tenant_id` argument and runs inside that tenant's context, so it can only reach its rows.
"""

from __future__ import annotations

from typing import Any

from celery import Task

from .context import tenant_context
from .models import Tenant


class TenantTask(Task):  # type: ignore[type-arg]
    """`@shared_task(base=TenantTask)`; call it with `.delay(..., tenant_id=tenant.pk)`.

    A missing `tenant_id`, an unknown tenant or a deactivated one raises: the task fails and
    nothing runs.
    """

    abstract = True
    typing = False  # Celery would compare the call with run(), which has no tenant_id

    def apply_async(  # type: ignore[override]
        self, args: Any = None, kwargs: Any = None, **options: Any
    ) -> Any:
        if not (kwargs or {}).get("tenant_id"):
            raise TypeError(f"{self.name} needs tenant_id")
        return super().apply_async(args, kwargs, **options)

    def __call__(self, *args: Any, tenant_id: int, **kwargs: Any) -> Any:
        tenant = Tenant.objects.get(pk=tenant_id, is_active=True)
        with tenant_context(tenant):
            return super().__call__(*args, **kwargs)
