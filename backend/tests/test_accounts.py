"""S1-07: custom user, memberships, tenant resolution through the real middleware."""

from __future__ import annotations

from typing import Any

import pytest
from accounts.models import DenialReason, Membership, User
from django.db import IntegrityError, transaction
from django.test import Client
from tenants.context import get_current_tenant_or_none, tenant_context
from tenants.exceptions import TenantContextMissing
from tenants.models import Tenant

from tests.testapp.models import Widget

pytestmark = pytest.mark.django_db


def make_user(email: str, tenant: Tenant | None = None, role: str = "viewer", **kw: Any) -> User:
    user = User.objects.create_user(email, "pw")
    if tenant is not None:
        Membership.objects.create(user=user, tenant=tenant, role=role, **kw)
    return user


@pytest.fixture
def two(settings: Any) -> dict[str, Tenant]:
    settings.ROOT_URLCONF = "tests.testapp.urls"
    tenants = {n: Tenant.objects.create(name=n, slug=n) for n in ("a", "b")}
    for n, t in tenants.items():
        with tenant_context(t):
            Widget.objects.create(name=f"w-{n}")
    return tenants


def get_widgets(user: User) -> Any:
    client = Client()
    client.force_login(user)
    return client.get("/widgets/")


def test_email_is_username_and_case_insensitive() -> None:
    user = User.objects.create_user("Mixed@Example.COM", "pw")
    assert user.email == "mixed@example.com"
    assert User.objects.get_by_natural_key("MIXED@example.com") == user
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create_user("mixed@example.com", "pw")


def test_create_user_requires_email() -> None:
    with pytest.raises(ValueError):
        User.objects.create_user("", "pw")


def test_active_member_gets_own_tenant(two: dict[str, Tenant]) -> None:
    user = make_user("a@x.com", two["a"])
    assert user.get_active_tenant() == two["a"]
    assert user.get_tenant_denial_reason() is None


def test_one_membership_per_user_enforced_by_db(two: dict[str, Tenant]) -> None:
    user = make_user("a@x.com", two["a"])
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(user=user, tenant=two["b"], role="viewer")


def test_invalid_role_rejected_by_db(two: dict[str, Tenant]) -> None:
    user = User.objects.create_user("a@x.com", "pw")
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(user=user, tenant=two["a"], role="owner")


@pytest.mark.parametrize("role", ["admin", "buyer", "viewer"])
def test_elevated_flag_only_on_approver(two: dict[str, Tenant], role: str) -> None:
    user = User.objects.create_user("a@x.com", "pw")
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(user=user, tenant=two["a"], role=role, can_approve_risky=True)
    Membership.objects.create(user=user, tenant=two["a"], role="approver", can_approve_risky=True)


def test_no_membership_gets_403(two: dict[str, Tenant]) -> None:
    response = get_widgets(make_user("n@x.com"))
    assert response.status_code == 403
    assert response.json()["code"] == DenialReason.NO_MEMBERSHIP
    assert get_current_tenant_or_none() is None


def test_inactive_membership_gets_403(two: dict[str, Tenant]) -> None:
    user = make_user("a@x.com", two["a"], is_active=False)
    response = get_widgets(user)
    assert response.status_code == 403
    assert response.json()["code"] == DenialReason.MEMBERSHIP_INACTIVE
    assert user.get_active_tenant() is None


def test_inactive_tenant_blocks_every_request(two: dict[str, Tenant]) -> None:
    user = make_user("a@x.com", two["a"])
    assert get_widgets(user).status_code == 200
    Tenant.objects.filter(pk=two["a"].pk).update(is_active=False)
    response = get_widgets(user)
    assert response.status_code == 403
    assert response.json()["code"] == DenialReason.TENANT_INACTIVE
    # The other tenant is unaffected.
    assert get_widgets(make_user("b@x.com", two["b"])).status_code == 200


def test_inactive_user_gets_no_tenant(two: dict[str, Tenant]) -> None:
    user = make_user("a@x.com", two["a"])
    user.is_active = False
    user.save()
    assert user.get_active_tenant() is None
    assert user.get_tenant_denial_reason() == DenialReason.USER_INACTIVE
    # An inactive user is not authenticated by the session backend at all.
    with pytest.raises(TenantContextMissing):
        Client().get("/widgets/")


def test_superuser_without_membership_is_denied(two: dict[str, Tenant]) -> None:
    root = User.objects.create_superuser("root@x.com", "pw")
    assert root.get_active_tenant() is None
    assert get_widgets(root).status_code == 403


def test_two_tenant_isolation_through_real_middleware(two: dict[str, Tenant]) -> None:
    ua = make_user("a@x.com", two["a"])
    ub = make_user("b@x.com", two["b"])
    assert get_widgets(ua).json() == {"names": ["w-a"]}
    assert get_widgets(ub).json() == {"names": ["w-b"]}
    assert get_current_tenant_or_none() is None


def test_user_never_resolves_to_another_tenants_membership(two: dict[str, Tenant]) -> None:
    ua = make_user("a@x.com", two["a"], role="admin")
    ub = make_user("b@x.com", two["b"], role="buyer")
    ma, mb = ua.get_active_membership(), ub.get_active_membership()
    assert ma is not None and mb is not None
    assert (ma.tenant_id, ma.role) == (two["a"].pk, "admin")
    assert (mb.tenant_id, mb.role) == (two["b"].pk, "buyer")
    assert ma.user_id == ua.pk and mb.user_id == ub.pk


def test_membership_listing_is_tenant_scoped(two: dict[str, Tenant]) -> None:
    make_user("a@x.com", two["a"])
    make_user("b@x.com", two["b"])
    with pytest.raises(TenantContextMissing):
        Membership.objects.in_current_tenant()
    with tenant_context(two["a"]):
        emails = [m.user.email for m in Membership.objects.in_current_tenant()]
    assert emails == ["a@x.com"]


# ---- security review fixes (F1 email, F4 passwords) --------------------------


def test_bulk_create_case_variant_refused() -> None:
    User.objects.bulk_create([User(email="a@x.com")])
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.bulk_create([User(email="A@x.com")])  # bypasses save(): DB must refuse


def test_unique_case_variants_cannot_coexist_via_update() -> None:
    User.objects.create_user("a@x.com", "pw")
    other = User.objects.create_user("b@x.com", "pw")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=other.pk).update(email="A@X.com")


@pytest.mark.parametrize("email", ["", "   ", "\t\n"])
def test_blank_email_refused(email: str) -> None:
    with pytest.raises(ValueError):
        User.objects.create_user(email, "pw")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.bulk_create([User(email=email)])


def test_create_user_strips_whitespace() -> None:
    assert User.objects.create_user("  Ok@X.com ", "pw").email == "ok@x.com"


def test_weak_passwords_rejected_by_validators() -> None:
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    for weak in ("password", "12345678", "short"):
        with pytest.raises(ValidationError):
            validate_password(weak)
    validate_password("correct-horse-battery-staple-91")
