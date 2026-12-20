"""TEST-ONLY database reset for tests that need real commits (S2-14).

Why: the append-only triggers on audit_auditevent refuse TRUNCATE (Postgres) and DELETE
(SQLite). pytest-django's `django_db(transaction=True)`, `manage.py flush` and `sqlflush`
empty tables that way, so they fail at teardown once an audit row exists.

How: instead of emptying tables, this module drops every table, view, sequence and function
in the public schema of the TEST database and runs `migrate` again. The triggers are never
disabled: they are dropped with the table and re-created by migration 0002, so the
database ends in the same state as a fresh test database. A post-condition check fails
loudly if the audit triggers are not installed and enabled afterwards.

Guards: it refuses to run unless the settings module is exactly config.settings_test and the
connection points at the very test database Django created for this session (recorded after
django_db_setup; Postgres name starting `test_`, or SQLite in memory). A failed
reset aborts the whole pytest session (pytest.exit) because the remaining tests would run
on a broken schema.

PRODUCTION CODE MUST NEVER IMPORT THIS MODULE. It lives under tests/ and an AST test
(tests/test_db_reset.py) fails if any non-test file names it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from audit.checks import PRIVILEGES, find_append_only_problems
from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, connections
from pytest_django.plugin import DjangoDbBlocker

POSTGRES_DROP_ALL = """
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT format('%I.%I', schemaname, tablename) AS n FROM pg_tables
             WHERE schemaname = 'public' LOOP
        EXECUTE 'DROP TABLE IF EXISTS ' || r.n || ' CASCADE';
    END LOOP;
    FOR r IN SELECT format('%I.%I', schemaname, viewname) AS n FROM pg_views
             WHERE schemaname = 'public' LOOP
        EXECUTE 'DROP VIEW IF EXISTS ' || r.n || ' CASCADE';
    END LOOP;
    FOR r IN SELECT format('%I.%I', schemaname, sequencename) AS n FROM pg_sequences
             WHERE schemaname = 'public' LOOP
        EXECUTE 'DROP SEQUENCE IF EXISTS ' || r.n || ' CASCADE';
    END LOOP;
    FOR r IN SELECT p.oid::regprocedure AS n FROM pg_proc p
             JOIN pg_namespace ns ON ns.oid = p.pronamespace
             WHERE ns.nspname = 'public'
               AND NOT EXISTS (SELECT 1 FROM pg_depend d
                               WHERE d.objid = p.oid AND d.deptype = 'e') LOOP
        EXECUTE 'DROP FUNCTION IF EXISTS ' || r.n || ' CASCADE';
    END LOOP;
END
$$
"""


class ResetRefused(RuntimeError):
    """The reset was refused because the target does not look like a test database."""


# alias -> name of the test database Django created for THIS session, recorded by the
# `django_db_setup` override in conftest.py. A database is only ever reset if its name equals
# the recorded one, so a `test_*` database that Django did not create is refused.
_CREATED_TEST_DATABASES: dict[str, str] = {}
SETTINGS_MODULE = "config.settings_test"


_CONFIGURED_NAMES: dict[str, str] = {}


def record_configured_names() -> None:
    """Remember each alias's configured NAME before Django can rename it (session start)."""
    for alias in connections:
        _CONFIGURED_NAMES[alias] = str(connections[alias].settings_dict["NAME"])


def was_test_database_created(alias: str = DEFAULT_DB_ALIAS) -> bool:
    """True only if the connection was renamed to the test name derived from the configured
    one (`test_<name>`, optionally with an xdist `_gwN` suffix; SQLite: a different,
    in-memory name). An unchanged name means Django created NO test database."""
    configured = _CONFIGURED_NAMES.get(alias)
    if configured is None:
        raise ResetRefused("configured database names were not recorded at session start")
    conn = connections[alias]
    name = str(conn.settings_dict["NAME"])
    if conn.vendor == "postgresql":
        prefix = f"test_{configured}"
        return name == prefix or name.startswith(prefix + "_")
    return name != configured and (name == ":memory:" or "mode=memory" in name)


def register_created_test_database(alias: str = DEFAULT_DB_ALIAS) -> None:
    """Called right after the session's test database is set up. Registers it only if Django
    really created one (see `was_test_database_created`); otherwise registers nothing."""
    if was_test_database_created(alias):
        _CREATED_TEST_DATABASES[alias] = str(connections[alias].settings_dict["NAME"])


def is_registered(alias: str = DEFAULT_DB_ALIAS) -> bool:
    return alias in _CREATED_TEST_DATABASES


def _assert_test_database(alias: str) -> None:
    if getattr(settings, "SETTINGS_MODULE", None) != SETTINGS_MODULE:
        raise ResetRefused(f"refusing to reset: settings module is {settings.SETTINGS_MODULE!r}")
    conn = connections[alias]
    name = str(conn.settings_dict["NAME"])
    created = _CREATED_TEST_DATABASES.get(alias)
    if created is None:
        raise ResetRefused("refusing to reset: django_db_setup has not created a test database")
    if name != created:
        raise ResetRefused(
            f"refusing to reset database {name!r}: not the test database created for this "
            f"session ({created!r})"
        )
    if conn.vendor == "postgresql":
        if not name.startswith("test_"):
            raise ResetRefused(f"refusing to reset database {name!r}: not a test_ database")
    elif conn.vendor == "sqlite":
        if name != ":memory:" and "mode=memory" not in name:
            raise ResetRefused(f"refusing to reset SQLite database {name!r}: not in memory")
    else:
        raise ResetRefused(f"unsupported database vendor {conn.vendor!r}")


def _drop_everything(alias: str) -> None:
    conn = connections[alias]
    if conn.in_atomic_block:
        raise ResetRefused("cannot reset inside a transaction; the test must have committed")
    if conn.vendor == "postgresql":
        with conn.cursor() as cur:
            # Keep the public schema itself (owner and ACL as provisioned); drop what the
            # migrations put in it. Dropping a table drops its triggers; no TRUNCATE or
            # DELETE is issued, so the append-only triggers never fire.
            cur.execute(POSTGRES_DROP_ALL)
    else:
        with conn.cursor() as cur:
            cur.execute("PRAGMA foreign_keys = OFF")
            cur.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")
            objects = cur.fetchall()
            # Triggers and indexes go with their tables; views and tables explicitly.
            for kind, name in objects:
                if kind in {"view", "table"}:
                    cur.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
            cur.execute("PRAGMA foreign_keys = ON")


def assert_append_only_triggers_installed(alias: str = DEFAULT_DB_ALIAS) -> None:
    """Post-condition: the audit triggers exist, are enabled and replica mode is off.

    The filter below matches message text produced by audit/checks.py (`has <PRIVILEGE>`,
    `column-level`); if those messages change the filter stops matching and the check fails
    loudly (safe direction). Privilege protection is asserted in tests/test_db_reset.py.

    Privilege problems are ignored here: the connecting test role is a superuser by design
    (see audit/README.md). They are proven separately with a restricted role in tests.
    """
    problems = [
        p
        for p in find_append_only_problems(connections[alias])
        if not any(f"has {priv}" in p for priv in PRIVILEGES) and "column-level" not in p
    ]
    if problems:
        raise AssertionError(f"audit append-only protection missing after reset: {problems}")


def reset_test_database(alias: str = DEFAULT_DB_ALIAS) -> None:
    """Replace `flush` for the test database: drop the schema, migrate, verify triggers.

    The caller must hold an unblocked database (see `transactional_audit_db`) and have no
    open transaction. Idempotent. Aborts the pytest session if the result cannot be trusted.
    """
    try:
        _assert_test_database(alias)
        conn = connections[alias]
        if conn.in_atomic_block:
            raise ResetRefused("cannot reset inside a transaction; the test must have committed")
        conn.close()  # drop pooled state and any cached plans for the old schema
        _drop_everything(alias)
        conn.close()
        call_command("migrate", database=alias, interactive=False, verbosity=0, run_syncdb=True)
        if apps.is_installed("django.contrib.contenttypes"):
            from django.contrib.contenttypes.models import ContentType

            ContentType.objects.clear_cache()
        assert_append_only_triggers_installed(alias)
    except ResetRefused:
        raise
    except BaseException as exc:
        pytest.exit(f"S2-14 test database reset failed, aborting the session: {exc!r}", 3)


@contextmanager
def transactional_database(
    blocker: DjangoDbBlocker, alias: str = DEFAULT_DB_ALIAS
) -> Iterator[None]:
    """Real-commit database for one test; the schema is rebuilt afterwards, pass or fail."""
    _assert_test_database(alias)
    with blocker.unblock():
        try:
            yield
        finally:
            try:
                reset_test_database(alias)
            except ResetRefused as exc:
                # Raising here would mask the test's own error and leave its committed rows
                # in the shared database for later tests.
                pytest.exit(f"S2-14 reset refused at teardown, aborting the session: {exc}", 3)
