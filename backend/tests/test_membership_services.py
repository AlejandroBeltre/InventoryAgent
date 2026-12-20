"""S1-12: tenant-scoped Membership, the service write path and each guard."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from accounts import services
from accounts._write_guard import service_writes
from accounts.exceptions import (
    ActorNotAdminError,
    BootstrapNotAllowedError,
    ElevatedFlagRoleError,
    InvalidRoleError,
    LastAdminError,
    MembershipConflictError,
    MembershipError,
    MembershipImmutableError,
    MembershipNotFoundError,
    MembershipWriteForbidden,
    NoChangeError,
    SelfChangeError,
    UserAlreadyMemberError,
    UserHasMembershipError,
)
from accounts.models import Membership, User
from django.core.exceptions import FieldError
from django.core.management import call_command
from django.db import IntegrityError, OperationalError, connection, models, transaction
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing, TenantScopingError
from tenants.models import Tenant, TenantManager

from tests.membership_helpers import member

pytestmark = pytest.mark.django_db


@pytest.fixture
def ta() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def tb() -> Tenant:
    return Tenant.objects.create(name="B", slug="b")


def user(email: str) -> User:
    return User.objects.create_user(email, "pw")


def mk(email: str, tenant: Tenant, role: str, **kw: Any) -> tuple[User, Membership]:
    u = user(email)
    return u, member(u, tenant, role, **kw)


# ---- structure ----------------------------------------------------------------


def test_default_and_base_manager_are_tenant_scoped() -> None:
    assert isinstance(Membership._default_manager, TenantManager)
    assert isinstance(Membership._base_manager, TenantManager)
    call_command("check")  # E001-E004 pass with Membership tenant-owned


def test_membership_is_not_exempt(settings: Any) -> None:
    assert "accounts.Membership" not in settings.TENANT_EXEMPT_MODELS
    assert "accounts.User" in settings.TENANT_EXEMPT_MODELS


def test_scoped_queries_fail_without_context(ta: Tenant) -> None:
    mk("a@x.com", ta, "admin")
    with pytest.raises(TenantContextMissing):
        list(Membership.objects.all())
    with pytest.raises(TenantContextMissing):
        Membership.objects.in_current_tenant()


def test_listing_shows_only_current_tenant(ta: Tenant, tb: Tenant) -> None:
    mk("a@x.com", ta, "admin")
    mk("b@x.com", tb, "admin")
    with tenant_context(ta):
        assert [m.user.email for m in Membership.objects.all()] == ["a@x.com"]
    with tenant_context(tb):
        assert [m.user.email for m in Membership.objects.all()] == ["b@x.com"]


def test_own_access_returns_only_that_users_membership(ta: Tenant, tb: Tenant) -> None:
    ua, ma = mk("a@x.com", ta, "admin")
    ub, mb = mk("b@x.com", tb, "viewer")
    assert Membership.own_access.resolve_for(ua) == ma
    assert Membership.own_access.resolve_for(ub) == mb
    assert Membership.own_access.resolve_for(user("none@x.com")) is None


def test_own_access_cannot_list(ta: Tenant) -> None:
    mk("a@x.com", ta, "admin")
    for call in (
        lambda: Membership.own_access.all(),
        lambda: Membership.own_access.filter(role="admin"),
        lambda: Membership.own_access.count(),
        lambda: Membership.own_access.get_queryset(),
    ):
        with pytest.raises(TenantScopingError):
            call()


@pytest.mark.parametrize("bad", [None, "a@x.com", 1])
def test_own_access_rejects_non_users(bad: Any) -> None:
    with pytest.raises(TypeError):
        Membership.own_access.resolve_for(bad)


def test_unsaved_user_rejected() -> None:
    with pytest.raises(TypeError):
        Membership.own_access.resolve_for(User(email="x@x.com"))


# ---- direct writes are refused --------------------------------------------------


def test_direct_writes_refused(ta: Tenant) -> None:
    u, m = mk("a@x.com", ta, "admin")
    other = user("o@x.com")
    with tenant_context(ta):
        with pytest.raises(MembershipWriteForbidden):
            Membership.objects.create(user=other, tenant=ta, role="viewer")
        with pytest.raises(MembershipWriteForbidden):
            Membership(user=other, tenant=ta, role="viewer").save()
        with pytest.raises(MembershipWriteForbidden):
            Membership.objects.bulk_create([Membership(user=other, tenant=ta, role="viewer")])
        with pytest.raises(MembershipWriteForbidden):
            Membership.objects.filter(pk=m.pk).update(role="viewer")
        with pytest.raises(MembershipWriteForbidden):
            Membership.objects.bulk_update([m], ["role"])
        with pytest.raises(MembershipWriteForbidden):
            Membership.objects.filter(pk=m.pk).delete()
        with pytest.raises(MembershipWriteForbidden):
            m.delete()
        m.role = "viewer"
        with pytest.raises(MembershipWriteForbidden):
            m.save()
    assert Membership.own_access.resolve_for(u).role == "admin"  # type: ignore[union-attr]


def test_own_access_instance_is_also_write_protected(ta: Tenant) -> None:
    u, _ = mk("a@x.com", ta, "admin")
    m = Membership.own_access.resolve_for(u)
    assert m is not None
    m.role = "viewer"
    with pytest.raises(MembershipWriteForbidden):
        m.save()


# ---- tenant and user are immutable (model and queryset level) ----------------------


def test_save_refuses_tenant_and_user_change(ta: Tenant, tb: Tenant) -> None:
    u, m = mk("a@x.com", ta, "admin")
    with service_writes(), tenant_context(ta):
        m.tenant = tb
        with pytest.raises(MembershipImmutableError):
            m.save()
        m.tenant = ta
        m.user = user("o@x.com")
        with pytest.raises(MembershipImmutableError):
            m.save()
    assert Membership.own_access.resolve_for(u).tenant_id == ta.pk  # type: ignore[union-attr]


@pytest.mark.parametrize("field", ["tenant", "tenant_id", "user", "user_id"])
def test_update_refuses_tenant_and_user(ta: Tenant, tb: Tenant, field: str) -> None:
    u, m = mk("a@x.com", ta, "admin")
    value = {"tenant": tb, "tenant_id": tb.pk, "user": u, "user_id": u.pk}[field]
    with service_writes(), tenant_context(ta):
        with pytest.raises(MembershipImmutableError):
            Membership.objects.filter(pk=m.pk).update(**{field: value})
        with pytest.raises(MembershipImmutableError):
            Membership.objects.bulk_update([m], [field])


# ---- service guards, table driven ---------------------------------------------------


@pytest.fixture
def org(ta: Tenant) -> dict[str, Any]:
    """Tenant A with two admins, a buyer and an approver."""
    out: dict[str, Any] = {}
    for key, role in (
        ("admin", "admin"),
        ("admin2", "admin"),
        ("buyer", "buyer"),
        ("appr", "approver"),
    ):
        out[key], out[f"m_{key}"] = mk(f"{key}@x.com", ta, role)
    return out


def test_create_membership_happy_path(
    ta: Tenant, org: dict[str, Any], audit_calls: list[Any]
) -> None:
    newbie = user("new@x.com")
    audit_calls.clear()
    with tenant_context(ta):
        m = services.create_membership(
            actor=org["admin"], user=newbie, role="approver", can_approve_risky=True
        )
    assert (m.tenant_id, m.user_id, m.role, m.can_approve_risky) == (
        ta.pk,
        newbie.pk,
        "approver",
        True,
    )
    [call] = audit_calls
    assert call.event == "membership.created"
    assert (call.tenant_id, call.actor_user_id, call.before) == (ta.pk, org["admin"].pk, None)
    assert call.after == {"role": "approver", "is_active": True, "can_approve_risky": True}


CASES: list[tuple[str, type[MembershipError]]] = [
    ("actor_buyer", ActorNotAdminError),
    ("actor_approver", ActorNotAdminError),
    ("actor_inactive_membership", ActorNotAdminError),
    ("actor_inactive_user", ActorNotAdminError),
    ("actor_without_membership", ActorNotAdminError),
    ("self_role", SelfChangeError),
    ("self_flag", SelfChangeError),
    ("self_deactivate", SelfChangeError),
    ("self_reactivate", SelfChangeError),
    ("create_self", SelfChangeError),
    ("invalid_role", InvalidRoleError),
    ("flag_on_buyer_create", ElevatedFlagRoleError),
    ("flag_on_buyer_set", ElevatedFlagRoleError),
    ("demote_flagged_approver", ElevatedFlagRoleError),
    ("already_member", UserAlreadyMemberError),
    ("no_change_role", NoChangeError),
    ("no_change_flag", NoChangeError),
    ("no_change_deactivate", NoChangeError),
    ("no_change_reactivate", NoChangeError),
    ("unknown_membership", MembershipNotFoundError),
]


@pytest.mark.parametrize(("case", "error"), CASES)
def test_guard_raises_typed_error_and_writes_nothing(
    case: str,
    error: type[MembershipError],
    ta: Tenant,
    org: dict[str, Any],
    audit_calls: list[Any],
) -> None:
    with tenant_context(ta):
        flagged = member(user("fl@x.com"), ta, "approver", can_approve_risky=True)
    admin, buyer_m, appr_m = org["admin"], org["m_buyer"], org["m_appr"]
    inactive_user, inactive = mk("ina@x.com", ta, "viewer", is_active=False)
    calls: dict[str, Any] = {
        "actor_buyer": lambda: services.change_role(
            actor=org["buyer"], membership_id=appr_m.pk, role="viewer"
        ),
        "actor_approver": lambda: services.deactivate_membership(
            actor=org["appr"], membership_id=buyer_m.pk
        ),
        "actor_inactive_membership": lambda: services.change_role(
            actor=inactive_user, membership_id=buyer_m.pk, role="viewer"
        ),
        "actor_inactive_user": lambda: _inactive_actor(org["admin2"], buyer_m),
        "actor_without_membership": lambda: services.change_role(
            actor=user("z@x.com"), membership_id=buyer_m.pk, role="viewer"
        ),
        "self_role": lambda: services.change_role(
            actor=admin, membership_id=org["m_admin"].pk, role="viewer"
        ),
        "self_flag": lambda: services.set_can_approve_risky(
            actor=admin, membership_id=org["m_admin"].pk, value=True
        ),
        "self_deactivate": lambda: services.deactivate_membership(
            actor=admin, membership_id=org["m_admin"].pk
        ),
        "self_reactivate": lambda: services.reactivate_membership(
            actor=admin, membership_id=org["m_admin"].pk
        ),
        "create_self": lambda: services.create_membership(actor=admin, user=admin, role="admin"),
        "invalid_role": lambda: services.change_role(
            actor=admin, membership_id=buyer_m.pk, role="owner"
        ),
        "flag_on_buyer_create": lambda: services.create_membership(
            actor=admin, user=user("n@x.com"), role="buyer", can_approve_risky=True
        ),
        "flag_on_buyer_set": lambda: services.set_can_approve_risky(
            actor=admin, membership_id=buyer_m.pk, value=True
        ),
        "demote_flagged_approver": lambda: services.change_role(
            actor=admin, membership_id=flagged.pk, role="viewer"
        ),
        "already_member": lambda: services.create_membership(
            actor=admin, user=org["buyer"], role="viewer"
        ),
        "no_change_role": lambda: services.change_role(
            actor=admin, membership_id=buyer_m.pk, role="buyer"
        ),
        "no_change_flag": lambda: services.set_can_approve_risky(
            actor=admin, membership_id=appr_m.pk, value=False
        ),
        "no_change_deactivate": lambda: services.deactivate_membership(
            actor=admin, membership_id=inactive.pk
        ),
        "no_change_reactivate": lambda: services.reactivate_membership(
            actor=admin, membership_id=buyer_m.pk
        ),
        "unknown_membership": lambda: services.change_role(
            actor=admin, membership_id=999999, role="viewer"
        ),
    }
    before = _state(ta)
    audit_calls.clear()
    with tenant_context(ta), pytest.raises(error):
        calls[case]()
    assert _state(ta) == before
    assert audit_calls == []


def _inactive_actor(actor: User, target: Membership) -> Membership:
    User.objects.filter(pk=actor.pk).update(is_active=False)
    actor.refresh_from_db()
    return services.change_role(actor=actor, membership_id=target.pk, role="viewer")


def _state(tenant: Tenant) -> list[tuple[Any, ...]]:
    with tenant_context(tenant):
        return list(
            Membership.objects.order_by("pk").values_list(
                "pk", "user_id", "tenant_id", "role", "is_active", "can_approve_risky"
            )
        )


def test_state_changes_and_audit_payloads(
    ta: Tenant, org: dict[str, Any], audit_calls: list[Any]
) -> None:
    admin = org["admin"]
    buyer_m, appr_m = org["m_buyer"], org["m_appr"]
    audit_calls.clear()
    with tenant_context(ta):
        services.change_role(actor=admin, membership_id=buyer_m.pk, role="viewer")
        services.set_can_approve_risky(actor=admin, membership_id=appr_m.pk, value=True)
        services.deactivate_membership(actor=admin, membership_id=buyer_m.pk)
        services.reactivate_membership(actor=admin, membership_id=buyer_m.pk)
        buyer = Membership.objects.get(pk=buyer_m.pk)
        appr = Membership.objects.get(pk=appr_m.pk)
    assert (buyer.role, buyer.is_active, appr.can_approve_risky) == ("viewer", True, True)
    assert [c.event for c in audit_calls] == [
        "membership.role_changed",
        "membership.risky_flag_changed",
        "membership.deactivated",
        "membership.reactivated",
    ]
    assert audit_calls[0].before["role"] == "buyer"
    assert audit_calls[0].after["role"] == "viewer"
    assert {c.actor_user_id for c in audit_calls} == {admin.pk}


# ---- last admin ---------------------------------------------------------------------


def test_last_admin_cannot_be_demoted_or_deactivated(ta: Tenant) -> None:
    a1, m1 = mk("a1@x.com", ta, "admin")
    a2, m2 = mk("a2@x.com", ta, "admin")
    with tenant_context(ta):
        services.change_role(actor=a1, membership_id=m2.pk, role="buyer")  # 2 -> 1 admin
        # a2 is no longer an admin, so cannot act; a1 is the last admin.
        with pytest.raises(ActorNotAdminError):
            services.change_role(actor=a2, membership_id=m1.pk, role="buyer")
        with pytest.raises(SelfChangeError):
            services.deactivate_membership(actor=a1, membership_id=m1.pk)
        # a second admin exists only through a service call; promote then protect.
        services.change_role(actor=a1, membership_id=m2.pk, role="admin")
        services.deactivate_membership(actor=a1, membership_id=m2.pk)
        assert Membership.objects.get(pk=m2.pk).is_active is False


def test_last_admin_guard_unit(ta: Tenant) -> None:
    """Through the API this is only reachable by a race (the actor is demoted between the
    actor check and the lock); the guard itself must still refuse the sole active admin."""
    _, m1 = mk("a1@x.com", ta, "admin")
    with tenant_context(ta):
        with pytest.raises(LastAdminError):
            services._guard_last_admin(m1, [m1])


def test_admin_rows_are_locked_inside_a_transaction(
    ta: Tenant, org: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite ignores FOR UPDATE, so assert the lock is requested (race-safety on Postgres)."""
    locked: list[str] = []
    original = models.QuerySet.select_for_update

    def spy(self: Any, *a: Any, **k: Any) -> Any:
        locked.append(self.model.__name__)
        return original(self, *a, **k)

    monkeypatch.setattr(models.QuerySet, "select_for_update", spy)
    with tenant_context(ta):
        services.deactivate_membership(actor=org["admin"], membership_id=org["m_admin2"].pk)
    # actor, target and admin rows are locked in ONE pass (single ordered query)
    assert locked.count("Membership") == 1


def test_concurrent_demotions_leave_one_admin(ta: Tenant) -> None:
    """Two admins demote each other in sequence: the second attempt must fail."""
    a1, m1 = mk("a1@x.com", ta, "admin")
    a2, m2 = mk("a2@x.com", ta, "admin")
    with tenant_context(ta):
        services.change_role(actor=a1, membership_id=m2.pk, role="viewer")
        with pytest.raises(MembershipError):
            services.change_role(actor=a2, membership_id=m1.pk, role="viewer")
        assert Membership.objects.filter(role="admin", is_active=True).count() == 1


# ---- cross tenant ---------------------------------------------------------------------


def test_admin_of_a_cannot_touch_b(ta: Tenant, tb: Tenant) -> None:
    admin_a, _ = mk("aa@x.com", ta, "admin")
    admin_b, mb_admin = mk("ab@x.com", tb, "admin")
    _, mb_buyer = mk("bb@x.com", tb, "buyer")
    before = _state(tb)
    attempts: list[Callable[[], Any]] = [
        lambda: services.change_role(actor=admin_a, membership_id=mb_buyer.pk, role="viewer"),
        lambda: services.set_can_approve_risky(
            actor=admin_a, membership_id=mb_buyer.pk, value=True
        ),
        lambda: services.deactivate_membership(actor=admin_a, membership_id=mb_buyer.pk),
        lambda: services.reactivate_membership(actor=admin_a, membership_id=mb_buyer.pk),
    ]
    with tenant_context(ta):
        for call in attempts:
            with pytest.raises(MembershipNotFoundError):
                call()
    assert _state(tb) == before


def test_admin_of_a_cannot_act_in_b_context(ta: Tenant, tb: Tenant) -> None:
    admin_a, _ = mk("aa@x.com", ta, "admin")
    newbie = user("n@x.com")
    with tenant_context(tb):
        with pytest.raises(ActorNotAdminError):
            services.create_membership(actor=admin_a, user=newbie, role="viewer")
    assert Membership.own_access.resolve_for(newbie) is None


def test_create_always_lands_in_current_tenant(ta: Tenant, tb: Tenant) -> None:
    admin_a, _ = mk("aa@x.com", ta, "admin")
    newbie = user("n@x.com")
    with tenant_context(ta):
        m = services.create_membership(actor=admin_a, user=newbie, role="viewer")
    assert m.tenant_id == ta.pk
    assert _state(tb) == []


def test_create_for_user_of_other_tenant_refused(ta: Tenant, tb: Tenant) -> None:
    admin_a, _ = mk("aa@x.com", ta, "admin")
    other, _ = mk("bb@x.com", tb, "viewer")
    with tenant_context(ta), pytest.raises(UserAlreadyMemberError):
        services.create_membership(actor=admin_a, user=other, role="viewer")
    assert _state(ta) != [] and len(_state(tb)) == 1


# ---- no context, bootstrap, audit hook -----------------------------------------------------


def test_services_fail_loudly_without_context(ta: Tenant, org: dict[str, Any]) -> None:
    with pytest.raises(TenantContextMissing):
        services.create_membership(actor=org["admin"], user=user("n@x.com"), role="viewer")
    with pytest.raises(TenantContextMissing):
        services.change_role(actor=org["admin"], membership_id=org["m_buyer"].pk, role="viewer")
    with pytest.raises(TenantContextMissing):
        services.bootstrap_membership(user=user("n2@x.com"), role="admin")


def test_bootstrap_only_creates_first_admin(ta: Tenant, tb: Tenant, audit_calls: list[Any]) -> None:
    u = user("first@x.com")
    with tenant_context(ta):
        with pytest.raises(BootstrapNotAllowedError):
            services.bootstrap_membership(user=user("x@x.com"), role="buyer")
        with pytest.raises(BootstrapNotAllowedError):
            services.bootstrap_membership(user=user("y@x.com"), role="approver")
        m = services.bootstrap_membership(user=u)
        assert m.role == "admin"
        # The tenant now has an active admin: no second bootstrap, whatever the role.
        with pytest.raises(BootstrapNotAllowedError):
            services.bootstrap_membership(user=user("z@x.com"), role="admin")
        with pytest.raises(BootstrapNotAllowedError):
            services.bootstrap_membership(user=user("w@x.com"), role="viewer")
    [call] = audit_calls
    assert (call.event, call.actor_user_id, call.target_membership_id) == (
        "membership.bootstrapped",
        None,
        m.pk,
    )
    with tenant_context(tb):  # another tenant without an admin is unaffected
        assert services.bootstrap_membership(user=user("tb@x.com")).tenant_id == tb.pk


def test_bootstrap_allowed_again_when_only_admin_is_inactive(ta: Tenant) -> None:
    _, m = mk("a1@x.com", ta, "admin")
    with service_writes(), tenant_context(ta):
        Membership.objects.filter(pk=m.pk).update(is_active=False)
    with tenant_context(ta):
        services.bootstrap_membership(user=user("a2@x.com"))


def test_bootstrap_still_checks_user_state(ta: Tenant) -> None:
    u, _ = mk("a1@x.com", ta, "viewer")
    with tenant_context(ta), pytest.raises(UserAlreadyMemberError):
        services.bootstrap_membership(user=u)


def test_unwired_audit_hook_fails_loudly_and_rolls_back(ta: Tenant, real_audit_hook: None) -> None:
    """Phase 1: no membership change can commit without an audit record."""
    admin, _ = mk_raw_admin(ta)
    newbie = user("n@x.com")
    with tenant_context(ta), pytest.raises(NotImplementedError):
        services.create_membership(actor=admin, user=newbie, role="viewer")
    assert Membership.own_access.resolve_for(newbie) is None


def mk_raw_admin(tenant: Tenant) -> tuple[User, Membership]:
    from tests.membership_helpers import raw_member

    u = user("root@x.com")
    return u, raw_member(u, tenant, "admin")


# ---- S1-12 security review fixes ---------------------------------------------------------


def test_user_with_membership_cannot_be_deleted(ta: Tenant, tb: Tenant) -> None:
    """F1: the collector never removes memberships behind the guards."""
    u, m = mk("a@x.com", ta, "admin")
    for ctx in (ta, tb, None):
        with tenant_context(ctx):
            with pytest.raises(UserHasMembershipError):
                u.delete()
            with pytest.raises(UserHasMembershipError):
                User.objects.filter(pk=u.pk).delete()
    assert Membership.own_access.resolve_for(u) == m


def test_membership_fk_is_protect() -> None:
    assert Membership._meta.get_field("user").remote_field.on_delete is models.PROTECT
    assert Membership._meta.get_field("tenant").remote_field.on_delete is models.PROTECT


def test_protect_blocks_collector_even_if_service_check_is_skipped(ta: Tenant) -> None:
    from django.db.models.deletion import ProtectedError

    u, _ = mk("a@x.com", ta, "admin")
    with tenant_context(ta), pytest.raises(ProtectedError):
        models.Model.delete(u)  # skips User.delete(): the PROTECT FK still refuses


def test_tenant_with_memberships_cannot_be_deleted(ta: Tenant) -> None:
    from django.db.models.deletion import ProtectedError

    mk("a@x.com", ta, "admin")
    with tenant_context(ta), pytest.raises(ProtectedError):
        ta.delete()


def test_user_without_membership_can_be_deleted_only_with_a_tenant_context(ta: Tenant) -> None:
    """The deletion collector reads memberships through the scoped manager: no context,
    no deletion (loud). Documented consequence of PROTECT on a tenant-scoped model."""
    free = user("free@x.com")
    with pytest.raises(TenantContextMissing):
        free.delete()
    with tenant_context(ta):
        free.delete()
    assert not User.objects.filter(email="free@x.com").exists()


def test_remove_membership_guards_and_audit(
    ta: Tenant, tb: Tenant, org: dict[str, Any], audit_calls: list[Any]
) -> None:
    _, other = mk("o@x.com", tb, "viewer")
    audit_calls.clear()
    with tenant_context(ta):
        with pytest.raises(SelfChangeError):
            services.remove_membership(actor=org["admin"], membership_id=org["m_admin"].pk)
        with pytest.raises(ActorNotAdminError):
            services.remove_membership(actor=org["buyer"], membership_id=org["m_appr"].pk)
        with pytest.raises(MembershipNotFoundError):
            services.remove_membership(actor=org["admin"], membership_id=other.pk)
        assert audit_calls == []
        services.remove_membership(actor=org["admin"], membership_id=org["m_appr"].pk)
        assert not Membership.objects.filter(pk=org["m_appr"].pk).exists()
    [call] = audit_calls
    assert call.event == "membership.removed"
    assert call.target_membership_id == org["m_appr"].pk
    assert call.before is not None and call.after == {}
    assert Membership.own_access.resolve_for(other.user) is not None  # tenant B untouched


def test_remove_last_admin_guard_unit_and_other_admin_removal(
    ta: Tenant, org: dict[str, Any]
) -> None:
    with tenant_context(ta):
        services.remove_membership(actor=org["admin"], membership_id=org["m_admin2"].pk)
        with pytest.raises(SelfChangeError):
            services.remove_membership(actor=org["admin"], membership_id=org["m_admin"].pk)


def test_save_base_and_plain_instance_writes_refused(ta: Tenant, tb: Tenant) -> None:
    """F2: save_base, and saving a new instance over an existing pk."""
    u, m = mk("a@x.com", ta, "admin")
    m.role = "viewer"
    with tenant_context(ta):
        with pytest.raises(MembershipWriteForbidden):
            m.save_base()
    other = user("o@x.com")
    with service_writes(), tenant_context(ta):
        clone = Membership(pk=m.pk, tenant=ta, user=other, role="viewer")
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                clone.save()  # force_insert: no UPDATE of the existing row
        with pytest.raises(MembershipWriteForbidden):
            Membership(tenant=ta, user=other, role="viewer").save_base()  # no force_insert
    assert Membership.own_access.resolve_for(u).role == "admin"  # type: ignore[union-attr]


def test_stale_actor_object_cannot_act(ta: Tenant, org: dict[str, Any]) -> None:
    """F3: activity of actor and tenant is re-read from the database."""
    stale = org["admin"]
    assert stale.is_active  # the in-memory object still says active
    User.objects.filter(pk=stale.pk).update(is_active=False)
    with tenant_context(ta):
        with pytest.raises(ActorNotAdminError):
            services.change_role(actor=stale, membership_id=org["m_buyer"].pk, role="viewer")
        with pytest.raises(ActorNotAdminError):
            services.create_membership(actor=stale, user=user("n@x.com"), role="viewer")


def test_stale_tenant_object_cannot_act(ta: Tenant, org: dict[str, Any]) -> None:
    Tenant.objects.filter(pk=ta.pk).update(is_active=False)
    assert ta.is_active  # stale in-memory tenant
    with tenant_context(ta), pytest.raises(ActorNotAdminError):
        services.change_role(actor=org["admin"], membership_id=org["m_buyer"].pk, role="viewer")


def test_stale_actor_membership_demoted_in_db(ta: Tenant, org: dict[str, Any]) -> None:
    with service_writes(), tenant_context(ta):
        Membership.objects.filter(pk=org["m_admin"].pk).update(role="viewer")
    with tenant_context(ta), pytest.raises(ActorNotAdminError):
        services.change_role(actor=org["admin"], membership_id=org["m_buyer"].pk, role="viewer")


def test_locking_query_is_one_ordered_pass(ta: Tenant, org: dict[str, Any]) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with tenant_context(ta), CaptureQueriesContext(connection) as ctx:
        services.deactivate_membership(actor=org["admin"], membership_id=org["m_admin2"].pk)
    selects = [q["sql"] for q in ctx.captured_queries if 'FROM "accounts_membership"' in q["sql"]]
    locking = [q for q in selects if "ORDER BY" in q and " OR " in q]
    assert len(locking) == 1 and 'ORDER BY "accounts_membership"."id"' in locking[0]


@pytest.mark.parametrize(
    ("sqlstate", "typed"), [("40P01", True), ("40001", True), ("08006", False)]
)
def test_deadlock_and_serialization_errors_become_typed(
    ta: Tenant, org: dict[str, Any], monkeypatch: pytest.MonkeyPatch, sqlstate: str, typed: bool
) -> None:
    class Cause(Exception):
        pass

    cause = Cause("x")
    cause.sqlstate = sqlstate  # type: ignore[attr-defined]

    def boom(*a: Any, **k: Any) -> Any:
        raise OperationalError("db") from cause

    monkeypatch.setattr(services, "_lock", boom)
    expected = MembershipConflictError if typed else OperationalError
    with tenant_context(ta), pytest.raises(expected):
        services.change_role(actor=org["admin"], membership_id=org["m_buyer"].pk, role="viewer")


@pytest.mark.parametrize(
    "lookup",
    [
        {"memberships__role": "admin"},
        {"memberships__tenant_id": 1},
        {"memberships": None},
    ],
)
def test_user_to_membership_joins_do_not_exist(ta: Tenant, lookup: dict[str, Any]) -> None:
    """F4: User is unscoped, so a reverse join to memberships would cross tenants."""
    mk("a@x.com", ta, "admin")
    with pytest.raises(FieldError):
        list(User.objects.filter(**lookup))
    with pytest.raises((FieldError, AttributeError)):
        list(User.objects.prefetch_related("memberships"))  # type: ignore[misc]
    with pytest.raises(FieldError):
        list(User.objects.values("memberships__role"))  # type: ignore[misc]
    assert not hasattr(User(), "memberships")


def test_db_trigger_blocks_tenant_and_user_change_in_raw_sql(ta: Tenant, tb: Tenant) -> None:
    """F9: the backstop holds even when every Python guard is skipped."""
    u, m = mk("a@x.com", ta, "admin")
    statements = {
        "tenant_id": "UPDATE accounts_membership SET tenant_id = %s WHERE id = %s",
        "user_id": "UPDATE accounts_membership SET user_id = %s WHERE id = %s",
    }
    values = {"tenant_id": tb.pk, "user_id": user("o@x.com").pk}
    for column, statement in statements.items():
        with pytest.raises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
            cur.execute(statement, [values[column], m.pk])
    with connection.cursor() as cur:  # an unrelated column still updates
        cur.execute("UPDATE accounts_membership SET is_active = %s WHERE id = %s", [False, m.pk])
    assert Membership.own_access.resolve_for(u).tenant_id == ta.pk  # type: ignore[union-attr]
