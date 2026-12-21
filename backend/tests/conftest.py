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

from tests.db_reset import (
    is_registered,
    record_configured_names,
    register_created_test_database,
    transactional_database,
    was_test_database_created,
)
from tests.harness.world import World, build_world


def pytest_sessionstart(session: pytest.Session) -> None:
    """Record configured database names before Django can rename them (S2-14)."""
    record_configured_names()


@pytest.fixture(scope="session")
def django_db_setup(
    request: pytest.FixtureRequest,
    django_db_setup: None,
    django_db_blocker: DjangoDbBlocker,
    django_db_keepdb: bool,
) -> Iterator[None]:
    """Extend pytest-django's setup so transactional_audit_db always has a test database.

    pytest-django creates test databases only for aliases the collected tests declare
    (`db`, `django_db`, ...). A selection containing only `transactional_audit_db` tests
    declares none, so no test database would exist and the connection would still point at
    the configured one. In that case this creates the test database itself. The created name
    is registered only if it is derived from the configured name; tests.db_reset resets
    nothing else (N1 of the S2-14 security review).
    """
    from django.test.utils import setup_databases, teardown_databases

    uses_fixture = any(
        "transactional_audit_db" in getattr(item, "fixturenames", ())
        for item in request.session.items
    )
    db_cfg = None
    with django_db_blocker.unblock():
        if uses_fixture and not was_test_database_created():
            db_cfg = setup_databases(
                verbosity=request.config.option.verbose,
                interactive=False,
                aliases={"default"},
                serialized_aliases=set(),
                keepdb=django_db_keepdb,
            )
        register_created_test_database()
    yield
    if db_cfg is not None and not django_db_keepdb:
        with django_db_blocker.unblock():
            teardown_databases(db_cfg, verbosity=request.config.option.verbose)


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
    if not is_registered():
        raise pytest.UsageError(
            "transactional_audit_db: no test database was created for this session; "
            "refusing to touch the configured database."
        )
    with transactional_database(django_db_blocker):
        yield


class Clock:
    """A movable offset applied to django.utils.timezone.now (and so to every token check)."""

    def __init__(self) -> None:
        self.offset = 0.0

    def advance(self, seconds: float) -> None:
        self.offset += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    from datetime import datetime, timedelta

    from django.contrib.auth.tokens import PasswordResetTokenGenerator
    from django.utils import timezone

    state = Clock()
    real_now = timezone.now
    monkeypatch.setattr(timezone, "now", lambda: real_now() + timedelta(seconds=state.offset))
    monkeypatch.setattr(
        PasswordResetTokenGenerator,
        "_now",
        lambda self: datetime.now() + timedelta(seconds=state.offset),  # noqa: DTZ005
    )
    return state
