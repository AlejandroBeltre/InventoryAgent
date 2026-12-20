"""Test-only helpers to create memberships without an acting admin."""

from __future__ import annotations

from typing import Any

from accounts.models import Membership, User
from tenants.context import tenant_context
from tenants.models import Tenant


def member(user: User, tenant: Tenant, role: str, **kw: Any) -> Membership:
    """Create a membership as test setup (any role), writing straight to the table.

    The production system path, bootstrap_membership, only creates a first admin, so
    test fixtures cannot use it. This skips service guards and audit on purpose.
    """
    return raw_member(user, tenant, role, **kw)


def raw_member(user: User, tenant: Tenant, role: str, **kw: Any) -> Membership:
    """Write straight to the table, skipping service guards (to hit DB constraints)."""
    from accounts._write_guard import service_writes

    with service_writes(), tenant_context(tenant):
        return Membership.objects.create(user=user, tenant=tenant, role=role, **kw)
