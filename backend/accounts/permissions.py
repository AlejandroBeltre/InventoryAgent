"""DRF permission classes per role and per action.

Every class fails closed and re-checks the membership itself: it does not trust
that the middleware ran. With token/JWT authentication the middleware sees an
anonymous user and sets no tenant, so the tenant-context check below denies the
request (loudly, 403) instead of letting it through. Nothing here sets the tenant.
"""

from __future__ import annotations

from typing import Any

from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from tenants.context import get_current_tenant_or_none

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
