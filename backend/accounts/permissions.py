"""DRF permission classes per role and per action.

Every class fails closed and re-checks the membership itself: it does not trust
that the middleware ran. With token/JWT authentication the middleware sees an
anonymous user and sets no tenant, so the tenant-context check below denies the
request (loudly, 403) instead of letting it through. Nothing here sets the tenant: with
JWT, tenants.api.TenantContextMixin does, after DRF authentication.
"""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from tenants.context import get_current_tenant, get_current_tenant_or_none

from .models import Membership, User
from .roles import Action, Role, role_allows


def active_membership_for(request: Request) -> Membership | None:
    """The requester's own active membership, only if it matches the current tenant."""
    user = request.user
    if not isinstance(user, User) or not user.is_authenticated:
        return None
    membership = user.get_active_membership()
    current = get_current_tenant_or_none()
    if membership is None or current is None or membership.tenant_id != current.pk:
        return None
    return membership


def _actions_of(membership: Membership | None) -> frozenset[Action]:
    if membership is None:
        return frozenset()
    role, elevated = Role(membership.role), membership.can_approve_risky
    return frozenset(action for action in Action if role_allows(role, action, elevated=elevated))


def allowed_actions(request: Request) -> frozenset[Action]:
    """What the requester may do in the current tenant. Empty without an active membership."""
    return _actions_of(active_membership_for(request))


def lock_allowed_actions(user: User) -> frozenset[Action]:
    """The same, read again from the database, and kept as it is until the transaction ends: the
    membership row is locked. Take this lock before those of the tenant and of any
    other row (accounts/locking.py)."""
    current = get_current_tenant()
    membership = (
        Membership.objects.select_for_update(no_key=True)
        .filter(user_id=user.pk, tenant=current, is_active=True)
        .first()
    )
    # After the wait for the lock: the user may have been deactivated in it.
    if not User.objects.filter(pk=user.pk, is_active=True).exists():
        return frozenset()
    return _actions_of(membership)


class TenantRequired(BasePermission):
    """The DRF DEFAULT permission (owner decision B, 2026-12-20).

    Allows only an authenticated user whose active membership belongs to the tenant that is
    set in the context. A view that forgets `permission_classes` therefore gets a clean 403
    (`no_active_tenant`) for a tokenless, tenantless, deactivated or cross-tenant caller, and
    never a 500 or an unscoped query. Views that must be reachable without a tenant (login,
    password reset, and the three tenant-optional views) say so explicitly.
    """

    message = _("Your account has no active organisation.")
    code = "no_active_tenant"

    def has_permission(self, request: Request, view: Any) -> bool:
        return active_membership_for(request) is not None


class HasAction(BasePermission):
    """Allow when the requester's role (and elevated flag) permits `action`."""

    action: Action

    def has_permission(self, request: Request, view: Any) -> bool:
        membership = active_membership_for(request)
        if membership is None:
            return False
        return role_allows(
            Role(membership.role), self.action, elevated=membership.can_approve_risky
        )


def require(action: Action) -> type[HasAction]:
    """Permission class for one action: `permission_classes = [require(Action.VIEW)]`."""
    return type(f"Can_{action.value}", (HasAction,), {"action": action})


class _IsRole(BasePermission):
    role: Role

    def has_permission(self, request: Request, view: Any) -> bool:
        membership = active_membership_for(request)
        return membership is not None and membership.role == self.role.value


class IsTenantAdmin(_IsRole):
    role = Role.ADMIN


class IsTenantBuyer(_IsRole):
    role = Role.BUYER


class IsTenantApprover(_IsRole):
    role = Role.APPROVER


class IsTenantViewer(_IsRole):
    role = Role.VIEWER


class IsElevatedApprover(BasePermission):
    """Approver role with the elevated flag (FR-F4). Does not implement approval."""

    def has_permission(self, request: Request, view: Any) -> bool:
        membership = active_membership_for(request)
        return membership is not None and role_allows(
            Role(membership.role), Action.APPROVE_RISKY_PO, elevated=membership.can_approve_risky
        )
