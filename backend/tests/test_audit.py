"""S1-10: append-only audit log. Three layers, each tested, plus tenant isolation."""

import ast
import os
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from accounts.models import User
from audit.context import correlation_scope
from audit.exceptions import (
    AppendOnlyViolation,
    AuditNotInTransaction,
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


@pytest.mark.parametrize("bad", ["", "created", "Item.Created", "a..b", "a.b c", "x" * 101])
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
        with pytest.raises(DatabaseError), transaction.atomic():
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


def test_audit_event_cannot_be_created_for_another_tenant(
    tenant_a: Tenant, tenant_b: Tenant
) -> None:
    with tenant_context(tenant_a), pytest.raises(TenantMismatch):
        AuditEvent(tenant=tenant_b, event_type="a.b").save()


def test_audit_queries_need_a_tenant() -> None:
    with pytest.raises(TenantContextMissing):
        AuditEvent.objects.count()


# ---- single entry point: only audit/ may build events ------------------------------------


def _event_construction_offenders(source: str, rel: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "AuditEvent":
                found.append(f"{rel}:{node.lineno} AuditEvent(...) constructed")
        if (
            isinstance(node, ast.Attribute)
            and node.attr in {"create", "get_or_create", "bulk_create"}
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "objects"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "AuditEvent"
        ):
            found.append(f"{rel}:{node.lineno} AuditEvent.objects.{node.attr}")
    return found


def test_only_audit_package_builds_events() -> None:
    skip = {"tests", "migrations", ".venv", "__pycache__", "venv"}
    offenders: list[str] = []
    for path in BACKEND.rglob("*.py"):
        parts = path.relative_to(BACKEND).parts
        if skip & set(parts) or parts[0] == "audit":
            continue
        offenders += _event_construction_offenders(
            path.read_text(encoding="utf-8"), path.relative_to(BACKEND).as_posix()
        )
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    ["AuditEvent(event_type='a.b')", "AuditEvent.objects.create(event_type='a.b')"],
)
def test_event_construction_ban_detects_offenders(snippet: str) -> None:
    assert _event_construction_offenders(snippet, "x.py") != []
