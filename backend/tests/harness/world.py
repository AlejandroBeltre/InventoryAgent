"""Two tenants, a user per role in each, outsiders, and sample catalog/history data."""

from __future__ import annotations

from dataclasses import dataclass, field

from accounts.models import Membership, User
from accounts.roles import Role
from catalog.models import Item, Location, Supplier
from catalog.services import ensure_default_location
from history.models import Sale
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

PASSWORD = "pw-for-tests-only"  # noqa: S105 - test fixture, never a real credential


@dataclass
class Side:
    tenant: Tenant
    users: dict[str, User] = field(default_factory=dict)  # role value -> user
    item: Item | None = None
    supplier: Supplier | None = None
    location: Location | None = None
    sale: Sale | None = None


@dataclass
class World:
    a: Side
    b: Side
    c: Side  # a DEACTIVATED tenant with its own users
    no_membership: User  # authenticated, belongs to no tenant
    superuser: User  # is_superuser + is_staff, belongs to no tenant
    inactive_member: User  # membership in tenant A switched off
    # Not modelled: a user in two tenants. Membership has a one-tenant-per-user
    # constraint (owner decision, S1-07); add it here when that constraint is lifted.

    @staticmethod
    def client_for(user: User) -> APIClient:
        """A client logged in through the session, so TenantMiddleware runs."""
        client = APIClient()
        client.force_login(user)
        return client


def _build_side(slug: str) -> Side:
    tenant = Tenant.objects.create(name=f"Tenant {slug}", slug=slug)
    side = Side(tenant=tenant)
    for role in Role:
        user = User.objects.create_user(f"{role.value}-{slug}@example.com", PASSWORD)
        Membership.objects.create(user=user, tenant=tenant, role=role.value)
        side.users[role.value] = user
    location = ensure_default_location(tenant)
    with tenant_context(tenant):
        side.location = location
        side.item = Item.objects.create(
            sku=f"SKU-{slug}", name=f"item-{slug}", unit_of_measure="ea"
        )
        side.supplier = Supplier.objects.create(name=f"supplier-{slug}")
        side.sale = Sale.objects.create(
            date="2026-01-01", item=side.item, location=location, quantity=3
        )
    return side


def build_world() -> World:
    a = _build_side("a")
    inactive = User.objects.create_user("inactive-member@example.com", PASSWORD)
    Membership.objects.create(user=inactive, tenant=a.tenant, role="admin", is_active=False)
    c = _build_side("c")
    c.tenant.is_active = False
    c.tenant.save(update_fields=["is_active"])
    return World(
        a=a,
        b=_build_side("b"),
        c=c,
        no_membership=User.objects.create_user("nobody@example.com", PASSWORD),
        superuser=User.objects.create_superuser("root@example.com", PASSWORD),
        inactive_member=inactive,
    )
