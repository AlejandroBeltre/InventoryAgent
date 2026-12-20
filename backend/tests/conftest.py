"""Shared test notes and fixtures.

LANDMINE (S1-10), SOLVED BY S2-14: audit_auditevent refuses UPDATE, DELETE and TRUNCATE
with database triggers. pytest-django's `django_db(transaction=True)` (and `manage.py
flush` / `sqlflush`) empty every table at teardown with TRUNCATE (Postgres) or DELETE
(SQLite), so any such test fails at teardown once an audit row exists.

Do NOT use `django_db(transaction=True)` or the `transactional_db` fixture in this
project, and never disable the triggers. A test that needs real commits (on_commit hooks,
Celery, concurrency) requests `transactional_audit_db` instead. It gives real autocommit
and, pass or fail, rebuilds the test database afterwards (drop everything the test role
owns, `migrate`, then verify the audit triggers are installed and enabled). Inside such a
test, call `tests.db_reset.reset_test_database()` where you would have called `flush`.
Cost: one migrate (a few seconds) per test, so keep these tests few. A failed rebuild
aborts the session. Production code must not import tests.db_reset (AST test in
tests/test_db_reset.py). Rolled-back `django_db` tests remain the default. See
audit/README.md.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pytest_django.plugin import DjangoDbBlocker

from tests.db_reset import register_created_test_database, transactional_database
from tests.harness.world import World, build_world


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup: None, django_db_blocker: DjangoDbBlocker) -> None:
    """Extend pytest-django's setup: record the test database Django created (S2-14).

    tests.db_reset resets only the database recorded here, never one that merely looks like
    a test database.
    """
    with django_db_blocker.unblock():
        register_created_test_database()


@pytest.fixture
def world(db: None) -> World:
    """Tenants A and B with one user per role each, an outsider and a superuser."""
    return build_world()


@pytest.fixture
def transactional_audit_db(
    request: pytest.FixtureRequest, django_db_setup: None, django_db_blocker: DjangoDbBlocker
) -> Iterator[None]:
    """Real-commit database access whose cleanup rebuilds the schema instead of flushing.

    Not combinable with pytest-django's own db fixtures or `django_db` marker: they would
    wrap the test in a transaction, or flush at teardown and trip the audit triggers.
    """
    conflicting = {"db", "transactional_db", "django_db_reset_sequences"} & set(
        request.fixturenames
    )
    if conflicting or request.node.get_closest_marker("django_db") is not None:
        raise pytest.UsageError(
            "transactional_audit_db cannot be combined with the django_db marker or the "
            f"fixtures {sorted(conflicting) or ['db']}: they would flush the audit table."
        )
    with transactional_database(django_db_blocker):
        yield
