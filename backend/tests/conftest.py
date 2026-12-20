"""Shared test notes and fixtures.

LANDMINE (S1-10): audit_auditevent refuses UPDATE, DELETE and TRUNCATE with database
triggers. pytest-django's `django_db(transaction=True)` (and `manage.py flush` /
`sqlflush`) empty every table at teardown with TRUNCATE (Postgres) or DELETE (SQLite),
so any such test now fails at teardown once an audit row exists. Do NOT disable the
triggers in production code. Options for a task that needs transactional tests: keep
the test in a normal (rolled back) `django_db` test and patch `on_commit`/autocommit
(pytest-django `django_capture_on_commit_callbacks`), or give that test module its own
database fixture that drops and recreates the test database. See audit/README.md.
"""

from __future__ import annotations

import pytest

from tests.harness.world import World, build_world


@pytest.fixture
def world(db: None) -> World:
    """Tenants A and B with one user per role each, an outsider and a superuser."""
    return build_world()
