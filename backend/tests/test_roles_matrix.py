"""S1-07: the role-vs-action matrix, and the DRF permission classes that enforce it."""

from __future__ import annotations

from typing import Any

import pytest
from accounts.models import User
from accounts.permissions import (
    IsElevatedApprover,
    IsTenantAdmin,
    IsTenantApprover,
    IsTenantBuyer,
    IsTenantViewer,
    require,
)
from accounts.roles import ROLE_ACTIONS, Action, Role, role_allows
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.views import APIView
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.membership_helpers import member

pytestmark = pytest.mark.django_db

A, B, P, V = Role.ADMIN, Role.BUYER, Role.APPROVER, Role.VIEWER

# The documented matrix: role -> allowed actions. Elevated is a separate column.
MATRIX: dict[Action, dict[Role, bool]] = {
    Action.VIEW: {A: True, B: True, P: True, V: True},
    Action.EDIT_DATA: {A: True, B: True, P: False, V: False},
    Action.CREATE_PO: {A: True, B: True, P: False, V: False},
    Action.APPROVE_PO: {A: False, B: False, P: True, V: False},
    Action.APPROVE_RISKY_PO: {A: False, B: False, P: False, V: False},
    Action.CANCEL_PO: {A: True, B: True, P: False, V: False},
    Action.PLACE_PO: {A: True, B: True, P: False, V: False},
    Action.MANAGE_USERS: {A: True, B: False, P: False, V: False},
    Action.MANAGE_APPROVAL_FLAGS: {A: True, B: False, P: False, V: False},
    Action.MANAGE_SETTINGS: {A: True, B: False, P: False, V: False},
    Action.VIEW_AUDIT_LOG: {A: True, B: False, P: False, V: False},
}
CASES = [(r, a, ok) for a, row in MATRIX.items() for r, ok in row.items()]


def test_matrix_covers_every_action_and_role() -> None:
    assert set(MATRIX) == set(Action)
    assert all(set(row) == set(Role) for row in MATRIX.values())
    assert set(ROLE_ACTIONS) == set(Role)


@pytest.mark.parametrize(("role", "action", "allowed"), CASES)
def test_role_allows_matches_matrix(role: Role, action: Action, allowed: bool) -> None:
    assert role_allows(role, action) is allowed


@pytest.mark.parametrize("role", list(Role))
def test_elevated_action_needs_flag_and_approver_role(role: Role) -> None:
    assert role_allows(role, Action.APPROVE_RISKY_PO, elevated=True) is (role is Role.APPROVER)
    # The flag adds nothing for any other action.
    for action in set(Action) - {Action.APPROVE_RISKY_PO}:
        assert role_allows(role, action, elevated=True) is MATRIX[action][role]


def _check(perm: type[BasePermission], user: User, tenant: Tenant | None) -> bool:
    request = APIRequestFactory().get("/")
    force_authenticate(request, user=user)
    drf_request = Request(request)
    drf_request.user = user
    if tenant is None:
        return perm().has_permission(drf_request, APIView())
    with tenant_context(tenant):
        return perm().has_permission(drf_request, APIView())


@pytest.fixture
def tenants() -> tuple[Tenant, Tenant]:
    return Tenant.objects.create(name="a", slug="a"), Tenant.objects.create(name="b", slug="b")


def _member(tenant: Tenant, role: Role, **kw: Any) -> User:
    user = User.objects.create_user(f"{role.value}{tenant.pk}{len(kw)}@x.com", "pw")
    member(user, tenant, role.value, **kw)
    return user


@pytest.mark.parametrize(("role", "action", "allowed"), CASES)
def test_drf_permission_matches_matrix(
    tenants: tuple[Tenant, Tenant], role: Role, action: Action, allowed: bool
) -> None:
    assert _check(require(action), _member(tenants[0], role), tenants[0]) is allowed


def test_role_classes(tenants: tuple[Tenant, Tenant]) -> None:
    classes = {A: IsTenantAdmin, B: IsTenantBuyer, P: IsTenantApprover, V: IsTenantViewer}
    for role in Role:
        user = _member(tenants[0], role)
        for other, cls in classes.items():
            assert _check(cls, user, tenants[0]) is (role is other)


def test_elevated_approver_class(tenants: tuple[Tenant, Tenant]) -> None:
    plain = _member(tenants[0], P)
    elevated = _member(tenants[0], P, can_approve_risky=True)
    assert _check(IsElevatedApprover, plain, tenants[0]) is False
    assert _check(IsElevatedApprover, elevated, tenants[0]) is True
    assert _check(require(Action.APPROVE_RISKY_PO), elevated, tenants[0]) is True
    assert _check(require(Action.APPROVE_RISKY_PO), plain, tenants[0]) is False


def test_denied_without_tenant_context(tenants: tuple[Tenant, Tenant]) -> None:
    """Token/JWT auth: middleware set no tenant, so permissions fail closed."""
    user = _member(tenants[0], A)
    assert _check(require(Action.VIEW), user, None) is False


def test_denied_when_context_is_another_tenant(tenants: tuple[Tenant, Tenant]) -> None:
    user = _member(tenants[0], A)
    assert _check(require(Action.VIEW), user, tenants[1]) is False


def test_denied_for_anonymous_and_inactive(tenants: tuple[Tenant, Tenant]) -> None:
    from django.contrib.auth.models import AnonymousUser

    request = Request(APIRequestFactory().get("/"))
    request.user = AnonymousUser()
    with tenant_context(tenants[0]):
        assert require(Action.VIEW)().has_permission(request, APIView()) is False
    Tenant.objects.filter(pk=tenants[0].pk).update(is_active=False)
    user = _member(tenants[0], A)
    tenants[0].refresh_from_db()
    assert _check(require(Action.VIEW), user, tenants[0]) is False
