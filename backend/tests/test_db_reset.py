"""S2-14: the test-only database reset keeps the append-only protection intact.

Proves, on SQLite locally and PostgreSQL in CI, that a test with real commits and an audit
row can finish (no flush, no disabled trigger), that the database is rebuilt afterwards,
that the triggers are installed and enabled after the reset and still refuse UPDATE,
DELETE (and TRUNCATE on Postgres), and that production code cannot import the helper.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from accounts.models import User
from audit.checks import PROTECTED_TABLES
from audit.models import AuditEvent, PlatformAuditEvent
from audit.services import record_event, record_platform_event
from django.db import DatabaseError, connection, transaction
from pytest_django.plugin import DjangoDbBlocker
from tenants.context import tenant_context
from tenants.models import Tenant

from tests import db_reset
from tests.db_reset import (
    ResetRefused,
    assert_append_only_triggers_installed,
    reset_test_database,
    transactional_database,
)

BACKEND = Path(__file__).resolve().parent.parent
IS_POSTGRES = connection.vendor == "postgresql"
TABLE = AuditEvent._meta.db_table
PLATFORM_TABLE = PlatformAuditEvent._meta.db_table
ALL_TABLES = [spec.table for spec in PROTECTED_TABLES]
ROLE = "audit_reset_test_role"


def _write_committed_event() -> int:
    tenant = Tenant.objects.create(name="R", slug="r")
    user = User.objects.create_user("reset@example.com", "pw")
    with tenant_context(tenant), transaction.atomic():
        return record_event(event_type="item.created", actor=user, payload={}).pk


def _write_committed_platform_event() -> int:
    user = User.objects.create_user("platform-reset@example.com", "pw")
    with transaction.atomic():
        return record_platform_event(
            event_type="user.created", actor=user, payload={"user_id": user.pk}
        ).pk


def _rows(table: str) -> int:
    with connection.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
        row = cur.fetchone()
    assert row is not None
    return int(row[0])


def _audit_rows() -> int:
    return _rows(TABLE)


def _assert_refused() -> None:
    """The triggers still refuse UPDATE, DELETE and (Postgres) TRUNCATE, on BOTH audit tables."""
    with connection.cursor() as cur:
        for table in ALL_TABLES:
            for statement in (
                f"UPDATE {table} SET payload = '{{}}'",  # noqa: S608
                f"DELETE FROM {table}",  # noqa: S608
            ):
                with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
                    cur.execute(statement)
            if IS_POSTGRES:
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
                    cur.execute(f"TRUNCATE {table}")


def _assert_triggers_enabled() -> None:
    assert_append_only_triggers_installed()
    with connection.cursor() as cur:
        for spec in PROTECTED_TABLES:
            if IS_POSTGRES:
                cur.execute(
                    "SELECT tgname, tgenabled FROM pg_trigger "
                    "WHERE tgrelid = %s::regclass AND NOT tgisinternal",
                    [spec.table],
                )
                assert dict(cur.fetchall()) == dict.fromkeys(spec.postgres_triggers, "O")
            else:
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = %s",
                    [spec.table],
                )
                assert {r[0] for r in cur.fetchall()} == set(spec.sqlite_triggers)


def _assert_restricted_role_still_cannot_write() -> None:
    """Postgres: privileges, not triggers, stop a SELECT/INSERT-only role. Rolled back."""
    with connection.cursor() as cur, pytest.raises(_Rollback):
        with transaction.atomic():
            cur.execute(f"CREATE ROLE {ROLE} NOLOGIN")
            cur.execute(f"GRANT USAGE ON SCHEMA public TO {ROLE}")
            for table in ALL_TABLES:
                cur.execute(f"GRANT SELECT, INSERT ON {table} TO {ROLE}")
                cur.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")  # undone by the rollback
            cur.execute(f"SET ROLE {ROLE}")
            for table in ALL_TABLES:
                for statement in (
                    f"UPDATE {table} SET payload = '{{}}'",  # noqa: S608
                    f"DELETE FROM {table}",  # noqa: S608
                    f"TRUNCATE {table}",
                ):
                    with (
                        pytest.raises(DatabaseError, match="permission denied"),
                        transaction.atomic(),
                    ):
                        cur.execute(statement)
            cur.execute("RESET ROLE")
            raise _Rollback


class _Rollback(Exception):
    pass


def test_transactional_test_with_audit_row_resets_and_keeps_protection(
    transactional_audit_db: None,
) -> None:
    """Real commit, then reset mid-test (the `flush` replacement), then re-prove protection."""
    _write_committed_event()
    _write_committed_platform_event()
    assert _audit_rows() == 1
    assert _rows(PLATFORM_TABLE) == 1
    assert not connection.in_atomic_block  # real autocommit, not a wrapped test

    reset_test_database()

    assert _audit_rows() == 0  # database really rebuilt
    assert _rows(PLATFORM_TABLE) == 0  # the platform table exists again and is empty
    assert Tenant.objects.count() == 0
    _assert_triggers_enabled()
    _write_committed_event()  # writing still works after the reset
    _write_committed_platform_event()  # row triggers need a row to fire on
    assert _rows(PLATFORM_TABLE) == 1
    _assert_refused()
    if IS_POSTGRES:
        _assert_restricted_role_still_cannot_write()
        with connection.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [ROLE])
            assert cur.fetchone() is None  # nothing leaked cluster-wide


def test_teardown_rebuilds_after_a_transactional_test_with_an_event(
    transactional_audit_db: None,
) -> None:
    """No flush at teardown: leaving an audit row behind must not fail this test."""
    _write_committed_event()
    assert _audit_rows() == 1


def test_next_transactional_test_starts_clean_and_protected(
    transactional_audit_db: None,
) -> None:
    """Runs after the test above: no row leaked, triggers installed and enabled."""
    assert _audit_rows() == 0
    assert _rows(PLATFORM_TABLE) == 0
    assert Tenant.objects.count() == 0
    _assert_triggers_enabled()
    _write_committed_event()
    _write_committed_platform_event()
    _assert_refused()


def test_cleanup_runs_when_the_test_body_raises(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker
) -> None:
    """Failure path: the reset happens in a finally block, pass or fail."""
    with pytest.raises(RuntimeError, match="boom"), transactional_database(django_db_blocker):
        _write_committed_event()
        raise RuntimeError("boom")
    with django_db_blocker.unblock():
        assert _audit_rows() == 0
        assert _rows(PLATFORM_TABLE) == 0
        _assert_triggers_enabled()


def test_fixture_refuses_to_combine_with_pytest_django_db_fixtures(
    request: pytest.FixtureRequest, db: None
) -> None:
    """`db` wraps the test in a transaction; a flush at teardown would trip the triggers."""
    with pytest.raises(pytest.UsageError, match="cannot be combined"):
        request.getfixturevalue("transactional_audit_db")


@pytest.mark.django_db
def test_reset_refused_inside_a_transaction() -> None:
    with pytest.raises(ResetRefused, match="inside a transaction"):
        reset_test_database()
    assert connection.is_usable()  # the refusal did not close the connection


def test_reset_refuses_a_non_test_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never drop a database that is not a test database."""
    settings_dict = connection.settings_dict
    name = settings_dict["NAME"]
    monkeypatch.setitem(settings_dict, "NAME", "inventory" if IS_POSTGRES else "db.sqlite3")
    try:
        with pytest.raises(ResetRefused):
            reset_test_database()
    finally:
        settings_dict["NAME"] = name


# ---- production code must never import the helper ----------------------------------------

# Files outside tests/ allowed to name the helper. Empty: nothing in production may.
DB_RESET_ALLOWLIST: set[str] = set()
BANNED = {"db_reset", "reset_test_database", "transactional_audit_db", "transactional_database"}


def _db_reset_offenders(source: str, rel: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: set[str] = set()
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.alias):
            names.update(node.name.split("."))
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.update(node.module.split("."))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.update(BANNED & set(node.value.replace(".", " ").split()))
        if names & BANNED:
            found.append(f"{rel}:{getattr(node, 'lineno', 0)} names the test-only DB reset")
        if isinstance(node, ast.Import | ast.ImportFrom):
            modules = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
            )
            if any(m == "tests" or m.startswith("tests.") for m in modules):
                found.append(f"{rel}:{node.lineno} production code imports the tests package")
    return found


def test_production_code_does_not_import_the_db_reset() -> None:
    """Scans everything outside tests/ (audit/, migrations and config included)."""
    skip = {".venv", "venv", "__pycache__"}
    offenders: list[str] = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND)
        if skip & set(rel.parts) or rel.parts[0] == "tests":
            continue
        if rel.as_posix() in DB_RESET_ALLOWLIST:
            continue
        offenders += _db_reset_offenders(path.read_text(encoding="utf-8"), rel.as_posix())
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "from tests.db_reset import reset_test_database",
        "from tests import db_reset",
        "import tests.db_reset",
        "import tests.db_reset as r",
        "reset_test_database()",
        "x.reset_test_database()",
        "importlib.import_module('tests.db_reset')",
        "def f(transactional_audit_db): pass",
        "from tests.testapp.models import Widget",
    ],
)
def test_db_reset_ban_detects_evasions(snippet: str) -> None:
    assert _db_reset_offenders(snippet, "x.py") != []


def test_db_reset_ban_ignores_unrelated_code() -> None:
    assert _db_reset_offenders("from audit.services import record_event", "x.py") == []


# ---- guards: only the database Django created, only the exact settings module ----------


def test_reset_refuses_a_test_named_database_not_created_by_django_db_setup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database that merely looks like a test database (`test_x`) is refused."""
    settings_dict = connection.settings_dict
    real = settings_dict["NAME"]
    fake = "test_x" if IS_POSTGRES else "file:memorydb_other?mode=memory&cache=shared"
    monkeypatch.setitem(settings_dict, "NAME", fake)
    try:
        with pytest.raises(ResetRefused, match="not the test database created"):
            reset_test_database()
    finally:
        settings_dict["NAME"] = real


def test_reset_refuses_when_no_test_database_was_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db_reset, "_CREATED_TEST_DATABASES", {})
    with pytest.raises(ResetRefused, match="has not created a test database"):
        reset_test_database()


@pytest.mark.parametrize(
    "module", ["evil.settings_test", "config.settings_test_evil", "config.settings"]
)
def test_reset_requires_the_exact_settings_module(settings: Any, module: str) -> None:
    settings.SETTINGS_MODULE = module
    with pytest.raises(ResetRefused, match="settings module"):
        reset_test_database()


@pytest.mark.skipif(not IS_POSTGRES, reason="Needs a throwaway Postgres database; runs in CI.")
def test_transactional_only_selection_never_touches_a_configured_test_named_database() -> None:
    """N1 regression: a run selecting only transactional_audit_db tests, with DATABASE_URL at
    a database named `test_*` that holds real data, must leave that data alone."""
    import psycopg

    cfg = connection.settings_dict
    sentinel_db = "test_s214_sentinel"
    derived_db = f"test_{sentinel_db}"

    def admin(sql: str) -> None:
        with psycopg.connect(
            dbname="postgres",
            user=cfg["USER"],
            password=cfg["PASSWORD"],
            host=cfg["HOST"],
            port=cfg["PORT"],
            autocommit=True,
        ) as conn:
            conn.execute(sql)

    for name in (sentinel_db, derived_db):
        admin(f'DROP DATABASE IF EXISTS "{name}"')
    admin(f'CREATE DATABASE "{sentinel_db}"')
    try:
        with psycopg.connect(
            dbname=sentinel_db,
            user=cfg["USER"],
            password=cfg["PASSWORD"],
            host=cfg["HOST"],
            port=cfg["PORT"],
            autocommit=True,
        ) as conn:
            conn.execute("CREATE TABLE precious (id int)")
            conn.execute("INSERT INTO precious VALUES (1)")
        url = (
            f"postgres://{cfg['USER']}:{cfg['PASSWORD']}@{cfg['HOST']}:{cfg['PORT']}/{sentinel_db}"
        )
        env = {**os.environ, "DATABASE_URL": url, "DJANGO_DEBUG": "1"}
        env.pop("CI", None)
        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "tests/test_db_reset.py::test_teardown_rebuilds_after_a_transactional_test_with_an_event",
            ],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        with psycopg.connect(
            dbname=sentinel_db,
            user=cfg["USER"],
            password=cfg["PASSWORD"],
            host=cfg["HOST"],
            port=cfg["PORT"],
        ) as conn:
            rows = conn.execute("SELECT id FROM precious").fetchall()
        assert rows == [(1,)], proc.stdout + proc.stderr  # sentinel data survived
        # the run itself used a freshly created test database, not the configured one
        assert proc.returncode == 0, proc.stdout + proc.stderr
    finally:
        for name in (derived_db, sentinel_db):
            admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
