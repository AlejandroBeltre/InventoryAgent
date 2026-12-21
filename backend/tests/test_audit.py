"""S1-10: append-only audit log. Three layers, each tested, plus tenant isolation."""

import ast
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from accounts.models import User
from audit.checks import audit_checks, check_audit_append_only, find_append_only_problems
from audit.context import _allow_write, correlation_scope
from audit.envflag import parse_strict_bool
from audit.exceptions import (
    AppendOnlyViolation,
    AuditNotInTransaction,
    AuditWriteForbidden,
    InvalidAuditEvent,
)
from audit.models import AuditEvent
from audit.services import (
    diff_snapshots,
    record_created,
    record_deleted,
    record_event,
    record_updated,
    snapshot,
)
from cryptography.fernet import Fernet
from django.apps import apps
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, connection, transaction
from django.db.models import ProtectedError
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing, TenantMismatch
from tenants.models import Tenant

from tests.testapp.models import Widget

pytestmark = pytest.mark.django_db

BACKEND = Path(__file__).resolve().parent.parent
IS_POSTGRES = connection.vendor == "postgresql"


@pytest.fixture
def tenant_a() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def tenant_b() -> Tenant:
    return Tenant.objects.create(name="B", slug="b")


@pytest.fixture
def user() -> User:
    return User.objects.create_user("u@example.com", "pw")


@pytest.fixture
def event(tenant_a: Tenant, user: User) -> AuditEvent:
    with tenant_context(tenant_a):
        return record_event(event_type="item.created", actor=user, payload={"k": 1})


def test_ci_runs_the_database_tests_on_postgres() -> None:
    """The DB-level tests only mean something on Postgres; CI must not fall back to SQLite."""
    if os.environ.get("CI"):
        assert connection.vendor == "postgresql"


# ---- record_event -------------------------------------------------------------


def test_record_event_stores_everything(tenant_a: Tenant, user: User) -> None:
    with tenant_context(tenant_a):
        widget = Widget.objects.create(name="w")
        with correlation_scope("req-1"):
            ev = record_event(
                event_type="widget.renamed",
                actor=user,
                target=widget,
                payload={"price": Decimal("1.50")},
            )
        ev.refresh_from_db()
        assert ev.tenant_id == tenant_a.pk
        assert ev.actor_id == user.pk
        assert ev.target_model == "testapp.Widget"
        assert ev.target_id == str(widget.pk)
        assert ev.payload == {"price": "1.50"}
        assert ev.correlation_id == "req-1"
        assert ev.created_at is not None


def test_system_actor_is_none(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        assert record_event(event_type="job.ran", actor=None).actor_id is None


def test_requires_tenant_context() -> None:
    with pytest.raises(TenantContextMissing):
        record_event(event_type="a.b", actor=None)


@pytest.mark.parametrize(
    "bad", ["", "created", "Item.Created", "a..b", "a.b c", "x" * 101, "a.b\n", "a.b\r\n", "\na.b"]
)
def test_rejects_bad_event_type(tenant_a: Tenant, bad: str) -> None:
    with tenant_context(tenant_a), pytest.raises(InvalidAuditEvent):
        record_event(event_type=bad, actor=None)


def test_rejects_non_json_payload(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a), pytest.raises(InvalidAuditEvent):
        record_event(event_type="a.b", actor=None, payload={"x": object()})


def test_rejects_unsaved_actor_and_target(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=User(email="x@example.com"))
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=None, target=Widget(name="unsaved"))


def test_rejects_target_from_another_tenant(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_b):
        foreign = Widget.objects.create(name="b")
    with tenant_context(tenant_a), pytest.raises(TenantMismatch):
        record_event(event_type="a.b", actor=None, target=foreign)


def test_refuses_outside_a_transaction(tenant_a: Tenant) -> None:
    """Simulate autocommit (a transactional test would make the flush hit the trigger)."""
    with tenant_context(tenant_a), patch.object(connection, "in_atomic_block", False):
        with pytest.raises(AuditNotInTransaction):
            record_event(event_type="a.b", actor=None)


def test_event_rolls_back_with_the_mutation(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(RuntimeError), transaction.atomic():
            widget = Widget.objects.create(name="w")
            record_event(event_type="widget.created", actor=None, target=widget)
            raise RuntimeError("mutation failed after the event")
        assert AuditEvent.objects.count() == 0
        assert Widget.objects.count() == 0


def test_failing_event_aborts_the_mutation(tenant_a: Tenant) -> None:
    """No swallowed exception: if the event is invalid, the caller's transaction fails."""
    with tenant_context(tenant_a):
        with pytest.raises(InvalidAuditEvent), transaction.atomic():
            Widget.objects.create(name="w")
            record_event(event_type="BAD", actor=None)
        assert Widget.objects.count() == 0


# ---- diff helpers ---------------------------------------------------------------


def test_snapshot_and_diff_helpers(tenant_a: Tenant, user: User) -> None:
    with tenant_context(tenant_a):
        widget = Widget.objects.create(name="old")
        before = snapshot(widget)
        widget.name = "new"
        widget.save()
        created = record_created(actor=user, obj=widget)
        updated = record_updated(actor=user, before=before, obj=widget)
        record_deleted(actor=user, obj=widget)
        assert created.event_type == "widget.created"
        assert updated.payload == {"changes": {"name": {"old": "old", "new": "new"}}}
        assert (
            AuditEvent.objects.filter(event_type="widget.deleted").get().payload["before"]["name"]
            == "new"
        )


def test_snapshot_never_contains_password(user: User) -> None:
    snap = snapshot(user)
    assert "password" not in snap
    assert "email" in snap
    assert "email" not in snapshot(user, exclude=["email"])


def test_diff_ignores_equal_values() -> None:
    assert diff_snapshots({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4}) == {
        "b": {"old": 2, "new": 3},
        "c": {"old": None, "new": 4},
    }


# ---- layer 1: Python ----------------------------------------------------------------


def test_python_save_on_existing_row_refused(tenant_a: Tenant, event: AuditEvent) -> None:
    with tenant_context(tenant_a):
        event.payload = {"tampered": True}
        with pytest.raises(AppendOnlyViolation):
            event.save()
        with pytest.raises(AppendOnlyViolation):
            event.save(update_fields=["payload"])
        fresh = AuditEvent.objects.get(pk=event.pk)
        assert fresh.payload == {"k": 1}


def test_python_preset_pk_cannot_overwrite(tenant_a: Tenant, event: AuditEvent) -> None:
    """A new instance with an existing pk would be an UPDATE; force_insert makes it fail."""
    with tenant_context(tenant_a):
        clone = AuditEvent(pk=event.pk, event_type="x.y", payload={"forged": True})
        with pytest.raises(DatabaseError), transaction.atomic(), _allow_write():
            clone.save()
        assert AuditEvent.objects.get(pk=event.pk).payload == {"k": 1}


def test_python_delete_refused(tenant_a: Tenant, event: AuditEvent) -> None:
    with tenant_context(tenant_a), pytest.raises(AppendOnlyViolation):
        event.delete()


def test_python_queryset_mutations_refused(tenant_a: Tenant, event: AuditEvent) -> None:
    with tenant_context(tenant_a):
        qs = AuditEvent.objects.all()
        with pytest.raises(AppendOnlyViolation):
            qs.update(payload={})
        with pytest.raises(AppendOnlyViolation):
            qs.delete()
        with pytest.raises(AppendOnlyViolation):
            AuditEvent.objects.filter(pk=event.pk).delete()
        with pytest.raises(AppendOnlyViolation):
            qs.bulk_update([event], ["payload"])
        with pytest.raises(AppendOnlyViolation):
            qs.bulk_create([AuditEvent(event_type="a.b")])
        with pytest.raises(AppendOnlyViolation):
            qs.update_or_create(pk=event.pk, defaults={"payload": {}})
        with pytest.raises(AppendOnlyViolation):
            AuditEvent.objects.update(payload={})
        assert AuditEvent.objects.count() == 1


def test_python_unscoped_queryset_also_refused(event: AuditEvent) -> None:
    qs = AuditEvent.objects.all_tenants()
    with pytest.raises(AppendOnlyViolation):
        qs.update(payload={})
    with pytest.raises(AppendOnlyViolation):
        qs.delete()


# ---- layer 2: database triggers ----------------------------------------------------------


def test_database_trigger_refuses_update_and_delete(event: AuditEvent) -> None:
    table = AuditEvent._meta.db_table
    with connection.cursor() as cur:
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            cur.execute(f"UPDATE {table} SET payload = '{{}}'")  # noqa: S608
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            cur.execute(f"DELETE FROM {table}")  # noqa: S608
        cur.execute(f"SELECT payload FROM {table} WHERE id = %s", [event.pk])  # noqa: S608
        assert cur.fetchone() is not None


@pytest.mark.skipif(not IS_POSTGRES, reason="TRUNCATE trigger exists only on Postgres")
def test_database_trigger_refuses_truncate(event: AuditEvent) -> None:
    table = AuditEvent._meta.db_table
    with connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # no pending FK trigger events
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            cur.execute(f"TRUNCATE {table}")  # noqa: S608


def test_actor_with_events_cannot_be_deleted(
    tenant_a: Tenant, event: AuditEvent, user: User
) -> None:
    """on_delete=PROTECT: deleting a user must not cascade into, or null out, audit rows."""
    with tenant_context(tenant_a), pytest.raises(ProtectedError), transaction.atomic():
        user.delete()
    with pytest.raises(TenantContextMissing):  # no tenant: fails loudly, never deletes
        user.delete()
    assert AuditEvent.objects.all_tenants().count() == 1


# ---- layer 3: privileges (Postgres only) -------------------------------------------------

ROLE = "audit_restricted_test_role"


def _pg_error_code(exc: BaseException) -> str | None:
    cause: Any = exc.__cause__
    return getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)


@pytest.mark.skipif(
    not IS_POSTGRES,
    reason="NFR-4 privilege test needs Postgres roles; SQLite has no privileges. Runs in CI.",
)
def test_restricted_role_cannot_update_or_delete(event: AuditEvent) -> None:
    table = AuditEvent._meta.db_table
    with connection.cursor() as cur:
        cur.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
        row = cur.fetchone()
        # Not a skip: a Postgres run that cannot create the role must fail, not pass silently.
        assert row is not None and row[0], "test DB user must be allowed to CREATE ROLE"
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # ALTER TABLE needs no pending events
        cur.execute(f"CREATE ROLE {ROLE} NOLOGIN")
        cur.execute(f"GRANT SELECT, INSERT ON {table} TO {ROLE}")
        cur.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")
        cur.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table])
        sequence = cur.fetchone()
        if sequence and sequence[0]:
            cur.execute(f"GRANT USAGE ON SEQUENCE {sequence[0]} TO {ROLE}")
        # Triggers would also refuse; drop them for this transaction (rolled back below) so
        # the failure we observe can only come from the privilege check.
        cur.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")

        cur.execute(f"SET ROLE {ROLE}")
        try:
            # positive control: the role can read and insert
            cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
            for statement, params in (
                (f"UPDATE {table} SET payload = '{{}}'", None),  # noqa: S608
                (f"DELETE FROM {table}", None),  # noqa: S608
                (f"TRUNCATE {table}", None),
            ):
                with pytest.raises(DatabaseError) as info, transaction.atomic():
                    cur.execute(statement, params)
                assert _pg_error_code(info.value) == "42501", statement  # insufficient_privilege
                assert "permission denied" in str(info.value)
            cur.execute(
                f"INSERT INTO {table} (tenant_id, event_type, target_model, target_id, "  # noqa: S608
                "payload, correlation_id, created_at) "
                "SELECT tenant_id, 'x.y', '', '', '{}', '', now() FROM " + table + " LIMIT 1"
            )
        finally:
            cur.execute("RESET ROLE")
        # the privileges, not the triggers, were what stopped the writes
        cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
        count = cur.fetchone()
        assert count is not None and count[0] == 2


@pytest.mark.skipif(not IS_POSTGRES, reason="Postgres-only trigger check")
def test_postgres_triggers_are_installed() -> None:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
            [AuditEvent._meta.db_table],
        )
        names = {r[0] for r in cur.fetchall()}
    assert names == {"audit_auditevent_no_update_delete", "audit_auditevent_no_truncate"}


# ---- tenant isolation ---------------------------------------------------------------------


def test_events_are_tenant_scoped(tenant_a: Tenant, tenant_b: Tenant, user: User) -> None:
    with tenant_context(tenant_a):
        mine = record_event(event_type="a.one", actor=user)
    with tenant_context(tenant_b):
        theirs = record_event(event_type="b.one", actor=None)
        assert list(AuditEvent.objects.all()) == [theirs]
        assert not AuditEvent.objects.filter(pk=mine.pk).exists()
        with pytest.raises(AuditEvent.DoesNotExist):
            AuditEvent.objects.get(pk=mine.pk)
    with tenant_context(tenant_a):
        assert list(AuditEvent.objects.all()) == [mine]


def test_save_base_cannot_forge_another_tenants_row(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(AuditWriteForbidden):
            AuditEvent(tenant_id=tenant_b.pk, event_type="forged.x").save_base(force_insert=True)
        with _allow_write(), pytest.raises(TenantMismatch):  # even with the gate open
            AuditEvent(tenant_id=tenant_b.pk, event_type="forged.x").save_base(force_insert=True)
        with _allow_write(), pytest.raises(TenantMismatch):
            AuditEvent(tenant=tenant_b, event_type="forged.x").save()
    assert AuditEvent.objects.all_tenants().count() == 0


def test_audit_queries_need_a_tenant() -> None:
    with pytest.raises(TenantContextMissing):
        AuditEvent.objects.count()


# ---- F2: writes only through record_event --------------------------------------------


def test_direct_construction_paths_are_refused(tenant_a: Tenant, user: User) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(AuditWriteForbidden):
            AuditEvent(event_type="po.approved").save()
        with pytest.raises(AuditWriteForbidden):
            AuditEvent.objects.create(event_type="po.approved")
        with pytest.raises(AuditWriteForbidden):
            AuditEvent.objects.filter().create(event_type="po.approved", actor=user)
        with pytest.raises(AuditWriteForbidden):
            AuditEvent.objects.all().create(event_type="po.approved")
        with pytest.raises(AuditWriteForbidden):
            AuditEvent._default_manager.create(event_type="po.approved")
        with pytest.raises(AuditWriteForbidden):
            AuditEvent.objects.get_or_create(event_type="po.approved")
        with pytest.raises(AuditWriteForbidden):
            AuditEvent.objects.all_tenants().create(tenant=tenant_a, event_type="po.approved")
        with pytest.raises(AuditWriteForbidden):
            AuditEvent(event_type="x.y").save_base(force_insert=True)
        with pytest.raises(AuditWriteForbidden):
            apps.get_model("audit", "AuditEvent")(event_type="x.y").save()
        existing = record_event(event_type="a.b", actor=None)
        with pytest.raises(AuditWriteForbidden):
            type(existing)(event_type="x.y").save()
        with pytest.raises(AuditWriteForbidden):
            existing.__class__(event_type="x.y").save()
        assert AuditEvent.objects.count() == 1


def test_write_gate_is_closed_after_record_event(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        record_event(event_type="a.b", actor=None)
        with pytest.raises(AuditWriteForbidden):
            AuditEvent(event_type="x.y").save()
        with pytest.raises(InvalidAuditEvent), transaction.atomic():
            record_event(event_type="BAD", actor=None)
        with pytest.raises(AuditWriteForbidden):  # gate also closed after a failed call
            AuditEvent(event_type="x.y").save()


# Only these files may name AuditEvent outside audit/ and tests/; empty until a reader
# (the S6-05 export) is added and reviewed.
# Nothing is allowlisted. config/settings.py lists "audit.PlatformAuditEvent" in
# TENANT_EXEMPT_MODELS: exactly that one string literal is blanked before the scan (every
# other ban still applies to the file), and tests/test_platform_audit.py pins that it is the
# only occurrence.
AUDIT_EVENT_ALLOWLIST: set[str] = set()
SETTINGS_LABEL_LITERAL = '"audit.PlatformAuditEvent"'
EVENT_MODELS = ("AuditEvent", "PlatformAuditEvent")
CREATE_ATTRS = {"create", "get_or_create", "update_or_create", "bulk_create", "save_base"}


def _chain_names(node: ast.AST) -> set[str]:
    """Every name and attribute along a receiver chain like A.objects.filter().create."""
    names: set[str] = set()
    while True:
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
            node = node.value
        elif isinstance(node, ast.Name):
            names.add(node.id)
            return names
        else:
            return names


def _mentions_audit_event(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in EVENT_MODELS:
            return True
        if isinstance(node, ast.Attribute) and node.attr in EVENT_MODELS:
            return True
        if isinstance(node, ast.alias) and node.name.split(".")[-1] in EVENT_MODELS:
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "AuditEvent" in node.value or node.value.lower().startswith("audit."):
                return True
    return False


PRIVATE_NAMES = {
    "_insert",
    "_do_insert",
    "_allow_write",
    "_write_allowed",
    "_allow_platform_write",
    "_platform_write_allowed",
}


def _private_api_offenders(tree: ast.AST, rel: str) -> list[str]:
    """Django insert internals and the audit gate: banned everywhere outside audit/ and tests."""
    found: list[str] = []
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.alias):
            name = node.name.split(".")[-1]
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "save_base"
            and "Model" in _chain_names(node.value)
        ):
            found.append(f"{rel}:{node.lineno} unbound Model.save_base")
        if name in PRIVATE_NAMES:
            found.append(f"{rel}:{getattr(node, 'lineno', 0)} private insert API {name}")
    return found


def _event_construction_offenders(source: str, rel: str) -> list[str]:
    tree = ast.parse(source)
    found: list[str] = _private_api_offenders(tree, rel)
    if not _mentions_audit_event(tree):
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.alias) and node.asname and node.name.endswith("AuditEvent"):
            found.append(f"{rel}: AuditEvent imported under an alias")  # also PlatformAuditEvent
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.endswith("AuditEvent") or node.value.lower() == "audit.auditevent":
                found.append(f"{rel}:{node.lineno} AuditEvent named as a string (get_model?)")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in EVENT_MODELS:
            found.append(f"{rel}:{node.lineno} AuditEvent(...) constructed")
        if isinstance(func, ast.Attribute):
            if func.attr in EVENT_MODELS:
                found.append(f"{rel}:{node.lineno} AuditEvent(...) via module attribute")
            if func.attr == "deserialize":
                found.append(f"{rel}:{node.lineno} deserialize( in a file using AuditEvent")
            if func.attr == "save_base":
                found.append(f"{rel}:{node.lineno} .save_base( in a file using AuditEvent")
            if func.attr == "__class__":
                found.append(f"{rel}:{node.lineno} .__class__(...) in a file using AuditEvent")
            if func.attr in CREATE_ATTRS and set(EVENT_MODELS) & _chain_names(func.value):
                found.append(f"{rel}:{node.lineno} AuditEvent...{func.attr}(")
        if (
            isinstance(func, ast.Call)
            and isinstance(func.func, ast.Name)
            and func.func.id == "type"
        ):
            found.append(f"{rel}:{node.lineno} type(x)(...) in a file using AuditEvent")
        if isinstance(func, ast.Call) and isinstance(func.func, ast.Attribute):
            if func.func.attr == "get_model":
                found.append(f"{rel}:{node.lineno} get_model(...)(...) in a file using AuditEvent")
    return found


def test_only_audit_package_builds_events() -> None:
    """Second layer behind the runtime gate. Scans everything except audit/ and backend/tests/
    (migrations and nested tests/ directories ARE scanned)."""
    skip = {".venv", "venv", "__pycache__"}
    offenders: list[str] = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND)
        if skip & set(rel.parts) or rel.parts[0] in {"audit", "tests"}:
            continue
        if rel.as_posix() in AUDIT_EVENT_ALLOWLIST:
            continue
        source = path.read_text(encoding="utf-8")
        if rel.as_posix() == "config/settings.py":
            assert source.count(SETTINGS_LABEL_LITERAL) == 1
            source = source.replace(SETTINGS_LABEL_LITERAL, '""')
        offenders += _event_construction_offenders(source, rel.as_posix())
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "AuditEvent(event_type='a.b')",
        "AuditEvent.objects.create(event_type='a.b')",
        "AuditEvent.objects.filter().create(event_type='a.b')",
        "AuditEvent.objects.all().create(event_type='a.b')",
        "AuditEvent._default_manager.create(event_type='a.b')",
        "AuditEvent.objects.all_tenants().create(event_type='a.b')",
        "AuditEvent.objects.bulk_create([])",
        "from audit.models import AuditEvent as AE",
        "import audit.models\naudit.models.AuditEvent(event_type='a.b')",
        "apps.get_model('audit', 'AuditEvent')(event_type='a.b')",
        "AuditEvent.save_base",
        "ev = AuditEvent.objects.first()\ntype(ev)(event_type='a.b')",
        "ev = AuditEvent.objects.first()\nev.__class__(event_type='a.b')",
        "ev = AuditEvent.objects.first()\nev.save_base(force_insert=True)",
        "m = apps.get_model('audit.AuditEvent')",
        "models.Model.save_base(ev, force_insert=True)",
        "qs._insert([obj], fields=[], using='default')",
        "qs.model._base_manager._insert([obj])",
        "obj._do_insert(manager, using, fields, returning)",
        "from audit.context import _allow_write",
        "import audit.context\naudit.context._allow_write()",
        "with _allow_write():\n    pass",
        "from audit.context import _write_allowed",
        "x = AuditEvent\nfor o in serializers.deserialize('json', data):\n    o.save()",
        "PlatformAuditEvent(event_type='a.b')",
        "PlatformAuditEvent.objects.create(event_type='a.b')",
        "PlatformAuditEvent.objects.filter().create(event_type='a.b')",
        "PlatformAuditEvent._default_manager.create(event_type='a.b')",
        "PlatformAuditEvent.objects.bulk_create([])",
        "from audit.models import PlatformAuditEvent as P",
        "import audit.models\naudit.models.PlatformAuditEvent(event_type='a.b')",
        "apps.get_model('audit', 'PlatformAuditEvent')(event_type='a.b')",
        "ev = PlatformAuditEvent.objects.first()\ntype(ev)(event_type='a.b')",
        "ev = PlatformAuditEvent.objects.first()\nev.save_base(force_insert=True)",
        "from audit.context import _allow_platform_write",
        "from audit.context import _platform_write_allowed",
    ],
)
def test_event_construction_ban_detects_evasions(snippet: str) -> None:
    if snippet == "AuditEvent.save_base":  # attribute only, not a call: not an offender
        assert _event_construction_offenders(snippet, "x.py") == []
        return
    assert _event_construction_offenders(snippet, "x.py") != []


def test_event_construction_ban_ignores_unrelated_code() -> None:
    assert _event_construction_offenders("type(x)(1)\nWidget.objects.create()", "x.py") == []
    assert _event_construction_offenders("serializers.deserialize('json', d)", "x.py") == []
    assert _event_construction_offenders("AuditEvent.objects.filter(a=1).count()", "x.py") == []


# ---- F3: actor and correlation id ----------------------------------------------------------


def test_actor_must_be_a_saved_user_instance(tenant_a: Tenant, user: User) -> None:
    class FakeActor:
        pk = user.pk

    with tenant_context(tenant_a):
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=FakeActor())  # type: ignore[arg-type]
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=AnonymousUser())  # type: ignore[arg-type]
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=User(email="unsaved@example.com"))
        wrong_model = Widget.objects.create(name="w")
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=wrong_model)
        assert record_event(event_type="a.b", actor=user).actor_id == user.pk


@pytest.mark.parametrize(
    "bad", ["", "x" * 65, "has space", "semi;colon", "new\nline", "ok\n", "\u00fcn\u00ef"]
)
def test_correlation_id_is_bounded(tenant_a: Tenant, bad: str) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=None, correlation_id=bad)
        with correlation_scope(bad), pytest.raises(InvalidAuditEvent):
            record_event(event_type="a.b", actor=None)
        ok = "req_1.2:abc-" + "z" * 52
        assert record_event(event_type="a.b", actor=None, correlation_id=ok).correlation_id == ok


# ---- F5: SQLite INSERT OR REPLACE ------------------------------------------------------------


@pytest.mark.skipif(IS_POSTGRES, reason="SQLite-only trigger")
def test_sqlite_insert_or_replace_is_refused(event: AuditEvent) -> None:
    table = AuditEvent._meta.db_table
    with connection.cursor() as cur, pytest.raises(DatabaseError, match="append-only"):
        with transaction.atomic():
            cur.execute(
                f"INSERT OR REPLACE INTO {table} (id, tenant_id, event_type, target_model, "  # noqa: S608
                "target_id, payload, correlation_id, created_at) "
                "SELECT id, tenant_id, 'x.y', '', '', '{}', '', created_at FROM " + table
            )


# ---- F1: guard on the real application role ----------------------------------------------------


def test_check_passes_when_triggers_present_on_sqlite_or_flags_privileged_role() -> None:
    problems = find_append_only_problems(connection)
    if IS_POSTGRES:
        # CI connects as a superuser: the guard must notice.
        assert any("has UPDATE" in p for p in problems)
    else:
        assert problems == []


def test_check_severity_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = ["role 'x' has UPDATE on audit_auditevent"]
    monkeypatch.setattr("audit.checks.find_append_only_problems", lambda c: fake)
    strict = audit_checks(require_restricted=True, connection=connection)
    lenient = audit_checks(require_restricted=False, connection=connection)
    assert [m.id for m in strict] == ["audit.E001"]
    assert [m.id for m in lenient] == ["audit.W001"]
    monkeypatch.setattr("audit.checks.find_append_only_problems", lambda c: [])
    assert audit_checks(require_restricted=True, connection=connection) == []


def test_registered_deploy_check_uses_the_setting(settings: Any) -> None:
    settings.AUDIT_REQUIRE_RESTRICTED_ROLE = True
    ids = [m.id for m in check_audit_append_only()]
    assert ids == (["audit.E001"] if IS_POSTGRES else [])
    settings.AUDIT_REQUIRE_RESTRICTED_ROLE = False
    ids = [m.id for m in check_audit_append_only()]
    assert ids == (["audit.W001"] if IS_POSTGRES else [])


# What production settings need besides the audit variables (S2-01): a JWT signing key and
# the frontend URL. Without them startup stops for THAT reason, which would make the
# audit-variable tests below pass vacuously.
PROD_ENV = {
    "JWT_SIGNING_KEY": "Zq8vN2mXk4Rt7Yb1Hs6Lw9Pd3Fc5Gj0A",
    "FRONTEND_BASE_URL": "https://app.example.test",
    "AUTH_ALLOWED_ORIGINS": "https://app.example.test",
    "AUTH_TRUSTED_PROXY_COUNT": "1",
    "MFA_ENCRYPTION_KEY": Fernet.generate_key().decode(),  # a key in the repo would be public
}


def test_setting_defaults_to_required_when_debug_is_off() -> None:
    code = (
        "import os; os.environ.pop('AUDIT_REQUIRE_RESTRICTED_ROLE', None); "
        "os.environ['DJANGO_DEBUG']='0'; os.environ['DJANGO_SECRET_KEY']='x'; "
        "import config.settings as s; print(s.AUDIT_REQUIRE_RESTRICTED_ROLE)"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **PROD_ENV},
    )
    assert out.stdout.strip() == "True"


@pytest.mark.skipif(not IS_POSTGRES, reason="Role privileges exist only on Postgres; runs in CI.")
def test_guard_passes_as_restricted_role_and_fails_as_superuser(event: AuditEvent) -> None:
    table = AuditEvent._meta.db_table
    role = "audit_guard_test_role"
    with connection.cursor() as cur:
        cur.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
        row = cur.fetchone()
        assert row is not None and row[0], "test DB user must be allowed to CREATE ROLE"
        cur.execute(f"CREATE ROLE {role} NOLOGIN")
        cur.execute(f"GRANT SELECT, INSERT ON {table} TO {role}")
        cur.execute("SELECT current_user")
        owner = cur.fetchone()
        assert owner is not None

        # as the connecting (super)user: privileges present, guard reports them
        as_super = find_append_only_problems(connection)
        assert {"has UPDATE", "has DELETE", "has TRUNCATE"} <= {
            " ".join(p.split()[2:4]) for p in as_super
        }
        assert [m.id for m in audit_checks(require_restricted=True, connection=connection)] == [
            "audit.E001"
        ]

        # as the restricted role: no problems, triggers enabled
        cur.execute(f"SET ROLE {role}")
        try:
            assert find_append_only_problems(connection) == []
            assert audit_checks(require_restricted=True, connection=connection) == []
        finally:
            cur.execute("RESET ROLE")

        # a disabled trigger or replica mode is reported even for the restricted role
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cur.execute(f"ALTER TABLE {table} DISABLE TRIGGER audit_auditevent_no_update_delete")
        cur.execute(f"SET ROLE {role}")
        try:
            problems = find_append_only_problems(connection)
            assert any("no_update_delete is not enabled" in p for p in problems)
        finally:
            cur.execute("RESET ROLE")
        cur.execute(f"ALTER TABLE {table} ENABLE TRIGGER audit_auditevent_no_update_delete")
        cur.execute("SET session_replication_role = replica")
        try:
            assert any(
                "session_replication_role" in p for p in find_append_only_problems(connection)
            )
        finally:
            cur.execute("SET session_replication_role = origin")


# ---- F11: strict parsing of AUDIT_REQUIRE_RESTRICTED_ROLE ---------------------------------


@pytest.mark.parametrize("raw", ["1", "true", "True", "YES", " on ", "TRUE"])
def test_strict_bool_true_spellings(raw: str) -> None:
    assert parse_strict_bool("X", raw) is True


@pytest.mark.parametrize("raw", ["0", "false", "False", "NO", "off", " Off "])
def test_strict_bool_false_spellings(raw: str) -> None:
    assert parse_strict_bool("X", raw) is False


@pytest.mark.parametrize("raw", ["", "ture", "treu", "2", "y", "enabled", "none", "nope", "tru"])
def test_strict_bool_rejects_typos(raw: str) -> None:
    with pytest.raises(ImproperlyConfigured):
        parse_strict_bool("X", raw)


def _settings_value(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    code = "import config.settings as s; print(s.AUDIT_REQUIRE_RESTRICTED_ROLE)"
    base = {k: v for k, v in os.environ.items() if k != "AUDIT_REQUIRE_RESTRICTED_ROLE"}
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        env={**base, "DJANGO_SECRET_KEY": "x", **PROD_ENV, **env},
    )


@pytest.mark.parametrize(
    ("value", "expected"), [("true", "True"), ("YES", "True"), ("0", "False"), ("off", "False")]
)
def test_settings_accept_defined_spellings_in_production(value: str, expected: str) -> None:
    out = _settings_value({"DJANGO_DEBUG": "0", "AUDIT_REQUIRE_RESTRICTED_ROLE": value})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == expected


@pytest.mark.parametrize("value", ["ture", "", "2", "enabled"])
def test_settings_typo_in_production_stops_startup(value: str) -> None:
    out = _settings_value({"DJANGO_DEBUG": "0", "AUDIT_REQUIRE_RESTRICTED_ROLE": value})
    assert out.returncode != 0
    assert "ImproperlyConfigured" in out.stderr


# ---- F12: column-level UPDATE -------------------------------------------------------------


@pytest.mark.skipif(not IS_POSTGRES, reason="Column privileges exist only on Postgres; runs in CI.")
def test_guard_detects_column_level_update_grant(event: AuditEvent) -> None:
    table = AuditEvent._meta.db_table
    role = "audit_column_grant_test_role"
    with connection.cursor() as cur:
        cur.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
        row = cur.fetchone()
        assert row is not None and row[0], "test DB user must be allowed to CREATE ROLE"
        cur.execute(f"CREATE ROLE {role} NOLOGIN")
        cur.execute(f"GRANT SELECT, INSERT ON {table} TO {role}")
        cur.execute(f"SET ROLE {role}")
        try:
            assert find_append_only_problems(connection) == []
        finally:
            cur.execute("RESET ROLE")
        cur.execute(f"GRANT UPDATE (payload) ON {table} TO {role}")
        cur.execute(f"SET ROLE {role}")
        try:
            problems = find_append_only_problems(connection)
            assert any("column-level UPDATE" in p for p in problems)
            assert not any("has UPDATE on" in p for p in problems)  # table-level check misses it
            assert [m.id for m in audit_checks(require_restricted=True, connection=connection)] == [
                "audit.E001"
            ]
        finally:
            cur.execute("RESET ROLE")


# ---- S2-17 F2: size and depth caps also apply to the tenant log -----------------------------


def test_record_event_caps_payload_size_and_depth(tenant_a: Tenant) -> None:
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(50):
        node["a"] = {}
        node = node["a"]
    with tenant_context(tenant_a):
        with pytest.raises(InvalidAuditEvent, match="nested"):
            record_event(event_type="a.b", actor=None, payload=deep)
        with pytest.raises(InvalidAuditEvent, match="larger"):
            record_event(event_type="a.b", actor=None, payload={"x": "y" * 20_000})
        record_event(event_type="a.b", actor=None, payload={"x": "y" * 1000, "n": {"m": [1, 2]}})
