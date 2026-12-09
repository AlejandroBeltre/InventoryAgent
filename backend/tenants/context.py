"""Current-tenant context, held in a ContextVar.

A ContextVar is isolated per thread and per asyncio task, so one request cannot
see another's tenant. Always set it through `tenant_context`, which restores the
previous value in a `finally`, including when the body raises. Celery tasks must
open their own `tenant_context`; nothing carries over from the web process.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from .exceptions import TenantContextMissing

if TYPE_CHECKING:
    from .models import Tenant

_current_tenant: ContextVar[Tenant | None] = ContextVar("current_tenant", default=None)


def get_current_tenant() -> Tenant:
    """Return the current tenant or raise TenantContextMissing."""
    tenant = _current_tenant.get()
    if tenant is None:
        raise TenantContextMissing(
            "No tenant is set in the current context. Wrap the code in "
            "tenant_context(tenant), or use all_tenants() for system jobs."
        )
    return tenant


def get_current_tenant_or_none() -> Tenant | None:
    """Return the current tenant, or None. For middleware and diagnostics only."""
    return _current_tenant.get()


@contextmanager
def tenant_context(tenant: Tenant | None) -> Iterator[None]:
    """Set the current tenant for the block; None explicitly clears it.

    The previous value is restored on exit, even on exceptions.
    """
    if tenant is not None and tenant.pk is None:
        raise ValueError("tenant_context requires a saved Tenant")
    token = _current_tenant.set(tenant)
    try:
        yield
    finally:
        _current_tenant.reset(token)
