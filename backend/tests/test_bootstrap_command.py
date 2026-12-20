"""S2-18: the bootstrap_membership management command.

Refusals write nothing (no membership, no audit event); dry run writes nothing; success
writes one membership and one membership.bootstrapped event with a null actor.
"""

from __future__ import annotations

import ast
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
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


ALLOWED_FROM_IMPORTS = {
    "__future__": {"annotations"},
    "typing": {"Any"},
    "accounts.exceptions": {"BootstrapReadbackFailed", "BootstrapRefused"},
    "accounts.services": {"bootstrap_first_admin"},
    "django.core.management.base": {"BaseCommand", "CommandError", "CommandParser"},
}
FORBIDDEN_CALLS = {"getattr", "hasattr", "setattr", "get_model", "import_module", "__import__"}
FORBIDDEN_NAMES = {"objects", "all_tenants", "tenant_context", "get_user_model", "transaction"}


def command_file_problems(source: str) -> list[str]:
    """Everything that makes the command more than: parse args, call one function, print."""
    tree = ast.parse(source)
    problems: list[str] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            problems.append(f"plain import at line {n.lineno}")
        elif isinstance(n, ast.ImportFrom):
            allowed = ALLOWED_FROM_IMPORTS.get(n.module or "")
            if n.level or allowed is None:
                problems.append(f"import from {n.module!r} at line {n.lineno}")
            else:
                extra = {a.name for a in n.names} - allowed
                if extra:
                    problems.append(f"imports {sorted(extra)} from {n.module}")
        elif isinstance(n, ast.Call):
            f = n.func
            name = (
                f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            )
            if name in FORBIDDEN_CALLS:
                problems.append(f"call to {name}() at line {n.lineno}")
            if name in {"join", "format"}:
                problems.append(f"string building via .{name}() at line {n.lineno}")
        elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add | ast.Mod):
            sides = (n.left, n.right)
            if any(isinstance(x, ast.Constant | ast.JoinedStr) for x in sides):
                problems.append(f"string concatenation or formatting at line {n.lineno}")
        elif isinstance(n, ast.Name) and n.id in FORBIDDEN_NAMES | FORBIDDEN_CALLS:
            problems.append(f"name {n.id}")
        elif isinstance(n, ast.Attribute) and n.attr in FORBIDDEN_NAMES | FORBIDDEN_CALLS:
            problems.append(f"attribute .{n.attr}")
    called = {
        n.func.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    if "bootstrap_first_admin" not in called:
        problems.append("does not call bootstrap_first_admin")
    return problems


def test_command_file_only_calls_the_service_function() -> None:
    assert command_file_problems(COMMAND.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "extra",
    [
        "from django.apps import apps\napps.get_model('accounts', 'Mem' + 'bership')",
        "from django.apps import apps",
        "import django.apps",
        "getattr(Command, 'x')",
        "hasattr(Command, 'x')",
        "from importlib import import_module\nimport_module('x')",
        "__import__('accounts.models')",
        "x = 'a' + 'b'",
        "x = 'a %s' % 'b'",
        "x = ''.join(['a', 'b'])",
        "x = '{}'.format(1)",
        "from accounts.models import Membership",
        "from accounts.services import create_membership",
        "from accounts.services import bootstrap_membership",
        "from accounts.models import User as U\nU.objects.all()",
        "from django.contrib.auth import get_user_model",
        "from django.db import transaction",
        "from django.core.management import call_command",
        "from django.core.management.base import BaseCommand as B, NoArgsCommand",
        "from . import x",
    ],
)
def test_command_file_mutations_are_caught(extra: str) -> None:
    source = COMMAND.read_text(encoding="utf-8") + "\n" + extra + "\n"
    assert command_file_problems(source) != [], extra


def test_command_file_must_call_the_service() -> None:
    source = COMMAND.read_text(encoding="utf-8").replace("bootstrap_first_admin(", "print(")
    assert "does not call bootstrap_first_admin" in command_file_problems(source)


def test_service_wrapper_needs_no_ambient_context(ta: Tenant) -> None:
    from accounts import services

    User.objects.create_user("u@x.com", "pw")
    report: Any = services.bootstrap_first_admin(tenant_ref="alpha", email="u@x.com")
    assert report.tenant_id == ta.pk and not report.dry_run


def test_readback_failure_is_loud_and_states_what_exists(
    ta: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    from accounts import services
    from django.db import DatabaseError

    def boom(**kwargs: Any) -> None:
        raise DatabaseError("read failed")

    monkeypatch.setattr(services, "AuditEvent", SimpleNamespace(objects=SimpleNamespace(get=boom)))
    u = User.objects.create_user("u@x.com", "pw")
    with pytest.raises(CommandError) as err:
        run("--tenant", "alpha", "--email", "u@x.com")
    with tenant_context(ta):
        [m] = list(Membership.objects.all())
        assert AuditEvent.objects.count() == 1  # the event was written with the admin
    msg = str(err.value)
    assert "WAS created" in msg and f"membership id {m.pk}" in msg and f"user id {u.pk}" in msg
    assert "could not be read back" in msg and "DatabaseError" in msg


def test_help_text_documents_gaps_and_numeric_tenants() -> None:
    from accounts.management.commands.bootstrap_membership import Command

    text = Command.help
    assert "--dry-run first" in text and "skip numbers" in text and "0001" in text
