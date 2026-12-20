"""S2-18: the bootstrap_membership management command.

Refusals write nothing (no membership, no audit event); dry run writes nothing; success
writes one membership and one membership.bootstrapped event with a null actor.
"""

from __future__ import annotations

import ast
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from accounts.models import Membership, User
from audit.models import AuditEvent
from django.core.management import call_command
from django.core.management.base import CommandError
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing
from tenants.models import Tenant

from tests.membership_helpers import member

pytestmark = pytest.mark.django_db

COMMAND = Path(__file__).resolve().parent.parent / (
    "accounts/management/commands/bootstrap_membership.py"
)


def run(*args: str) -> str:
    out = StringIO()
    call_command("bootstrap_membership", *args, stdout=out)
    return out.getvalue()


def counts() -> tuple[int, int]:
    return (
        sum(1 for _ in _all_memberships()),
        AuditEvent.objects.all_tenants().count(),
    )


def _all_memberships() -> list[Membership]:
    out: list[Membership] = []
    for t in Tenant.objects.all():
        with tenant_context(t):
            out += list(Membership.objects.all())
    return out


@pytest.fixture
def ta() -> Tenant:
    return Tenant.objects.create(name="A", slug="alpha")


@pytest.fixture
def tb() -> Tenant:
    return Tenant.objects.create(name="B", slug="beta")


def refused(*args: str, code: str) -> None:
    before = counts()
    with pytest.raises(CommandError) as err:
        run(*args)
    assert f"({code})" in str(err.value)
    assert counts() == before  # nothing written on refusal


def test_success_by_slug_and_id_prints_ids_and_writes_audit(ta: Tenant, tb: Tenant) -> None:
    u = User.objects.create_user("Boss@X.com", "pw-secret-1")
    out = run("--tenant", "alpha", "--email", "boss@x.com")
    with tenant_context(ta):
        [m] = list(Membership.objects.all())
        assert (m.user_id, m.role, m.is_active, m.can_approve_risky) == (u.pk, "admin", True, False)
        [ev] = list(AuditEvent.objects.all())
    assert ev.event_type == "membership.bootstrapped"
    assert ev.actor_id is None
    assert (ev.target_model, ev.target_id) == ("accounts.Membership", str(m.pk))
    assert ev.payload["target_user_id"] == u.pk
    assert ev.payload["after"] == {"role": "admin", "is_active": True, "can_approve_risky": False}
    for expected in (f"tenant: alpha (id {ta.pk})", f"user id: {u.pk}"):
        assert expected in out
    assert f"membership id: {m.pk}" in out
    assert f"audit event id: {ev.pk}" in out
    assert "pw-secret-1" not in out and "password" not in out.lower() and "pbkdf2" not in out
    # by numeric id, for the other tenant
    u2 = User.objects.create_user("b@x.com", "pw")
    run("--tenant", str(tb.pk), "--email", u2.email)
    with tenant_context(tb):
        assert Membership.objects.get().user_id == u2.pk
    # the first tenant is untouched by the second run
    with tenant_context(ta):
        assert Membership.objects.count() == 1


def test_unknown_tenant(ta: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw")
    refused("--tenant", "nope", "--email", "u@x.com", code="tenant_not_found")
    refused("--tenant", "99999", "--email", "u@x.com", code="tenant_not_found")


def test_inactive_tenant(ta: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw")
    Tenant.objects.filter(pk=ta.pk).update(is_active=False)
    refused("--tenant", "alpha", "--email", "u@x.com", code="tenant_inactive")


def test_unknown_user_is_not_created(ta: Tenant) -> None:
    refused("--tenant", "alpha", "--email", "ghost@x.com", code="user_not_found")
    assert not User.objects.filter(email="ghost@x.com").exists()


def test_inactive_user(ta: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw", is_active=False)
    refused("--tenant", "alpha", "--email", "u@x.com", code="user_inactive")


def test_tenant_already_administered(ta: Tenant) -> None:
    member(User.objects.create_user("a@x.com", "pw"), ta, "admin")
    User.objects.create_user("u@x.com", "pw")
    refused("--tenant", "alpha", "--email", "u@x.com", code="tenant_administered")


def test_user_already_member_of_another_tenant(ta: Tenant, tb: Tenant) -> None:
    u = User.objects.create_user("u@x.com", "pw")
    member(u, tb, "viewer")
    refused("--tenant", "alpha", "--email", "u@x.com", code="user_already_member")
    with pytest.raises(CommandError, match="another tenant"):
        run("--tenant", "alpha", "--email", "u@x.com")


def test_user_already_member_of_same_tenant(ta: Tenant) -> None:
    u = User.objects.create_user("u@x.com", "pw")
    member(u, ta, "viewer")
    with pytest.raises(CommandError, match="this tenant"):
        run("--tenant", "alpha", "--email", "u@x.com")


def test_slug_and_id_ambiguity_is_refused(ta: Tenant, tb: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw")
    Tenant.objects.create(name="N", slug=str(ta.pk))  # slug equals another tenant's id
    refused("--tenant", str(ta.pk), "--email", "u@x.com", code="tenant_ambiguous")


def test_dry_run_writes_nothing_but_runs_every_check(ta: Tenant, tb: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw")
    before = counts()
    out = run("--tenant", "alpha", "--email", "u@x.com", "--dry-run")
    assert "DRY RUN" in out and counts() == before
    # then a real run still works (nothing was consumed or half-written)
    run("--tenant", "alpha", "--email", "u@x.com")
    assert counts() == (before[0] + 1, before[1] + 1)


def test_dry_run_still_refuses(ta: Tenant) -> None:
    refused("--tenant", "alpha", "--email", "ghost@x.com", "--dry-run", code="user_not_found")
    member(User.objects.create_user("a@x.com", "pw"), ta, "admin")
    User.objects.create_user("u@x.com", "pw")
    refused("--tenant", "alpha", "--email", "u@x.com", "--dry-run", code="tenant_administered")


def test_second_run_is_refused(ta: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw")
    User.objects.create_user("v@x.com", "pw")
    run("--tenant", "alpha", "--email", "u@x.com")
    refused("--tenant", "alpha", "--email", "v@x.com", code="tenant_administered")


def test_required_arguments() -> None:
    with pytest.raises(CommandError):
        call_command("bootstrap_membership")
    with pytest.raises(CommandError):
        call_command("bootstrap_membership", "--tenant", "alpha")


def test_tenant_scoped_manager_still_protects(ta: Tenant) -> None:
    User.objects.create_user("u@x.com", "pw")
    run("--tenant", "alpha", "--email", "u@x.com")
    with pytest.raises(TenantContextMissing):  # the command left no context behind
        Membership.objects.count()
    with pytest.raises(TenantContextMissing):
        AuditEvent.objects.count()


# ---- the allowlisted file stays thin ---------------------------------------------------


def test_command_file_only_calls_the_service_function() -> None:
    tree = ast.parse(COMMAND.read_text(encoding="utf-8"))
    from_accounts = [
        (n.module, sorted(a.name for a in n.names))
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("accounts")
    ]
    assert sorted(from_accounts) == [
        ("accounts.exceptions", ["BootstrapRefused"]),
        ("accounts.services", ["bootstrap_first_admin"]),
    ]
    imported = {
        (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
    }
    assert imported <= {"__future__", "typing", "accounts", "django"}
    assert not any(isinstance(n, ast.Import) for n in ast.walk(tree))
    calls = {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name | ast.Attribute)
    }
    forbidden = {"objects", "all_tenants", "tenant_context", "get_user_model", "transaction"}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not (forbidden & (names | attrs))
    assert "bootstrap_first_admin" in calls


def test_service_wrapper_needs_no_ambient_context(ta: Tenant) -> None:
    from accounts import services

    User.objects.create_user("u@x.com", "pw")
    report: Any = services.bootstrap_first_admin(tenant_ref="alpha", email="u@x.com")
    assert report.tenant_id == ta.pk and not report.dry_run
