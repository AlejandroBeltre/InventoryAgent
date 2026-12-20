"""Test-only helpers to create memberships without an acting admin."""

from __future__ import annotations

from typing import Any

from accounts.models import Membership, User
from accounts.services import bootstrap_membership
from tenants.context import tenant_context
from tenants.models import Tenant


def member(user: User, tenant: Tenant, role: str, **kw: Any) -> Membership:
    """Create a membership through the system path (valid inputs only)."""
    if kw.get("is_active") is False:
        return raw_member(user, tenant, role, **kw)
    with tenant_context(tenant):
        return bootstrap_membership(user=user, role=role, **kw)


def raw_member(user: User, tenant: Tenant, role: str, **kw: Any) -> Membership:
    """Write straight to the table, skipping service guards (to hit DB constraints)."""
    from accounts._write_guard import service_writes

    with service_writes(), tenant_context(tenant):
        return Membership.objects.create(user=user, tenant=tenant, role=role, **kw)
