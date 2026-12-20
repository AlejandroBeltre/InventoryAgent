"""Private switch that lets only accounts.services write Membership rows.

Two layers, both opened and closed by `service_writes()`:

1. Python: Membership.save(), delete() and the write methods of its queryset raise
   MembershipWriteForbidden unless a ContextVar depth counter is above zero (per thread
   and per task).
2. Database (S2-15): triggers on accounts_membership (migration 0006) refuse INSERT,
   UPDATE and DELETE unless a transaction-scoped flag is set. This is the control that
   still holds for raw SQL, a plain QuerySet, a ContentType-resolved model or a plain
   Manager.
   - PostgreSQL: `set_config('app.membership_service_write', <txid>, true)` (the same
     as SET LOCAL). The value is the current transaction id, so a leaked or session
     level value from an earlier transaction never matches. It is reset to '' on normal
     exit; on an exception the surrounding atomic() rolls back, and a rollback undoes a
     SET LOCAL (also back to a savepoint), so nothing is left set.
   - SQLite has no session variables. The flag is one row in the table
     accounts_membership_write_flag, inserted and deleted inside the same transaction.
     An uncommitted row is invisible to other connections, a rollback removes it.

`service_writes()` always opens its own transaction.atomic() so the flag can never be
set outside a transaction (where SET LOCAL would last one statement only).
Importing this module outside accounts/ and tests is banned by the hardening tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import connection, transaction

from .exceptions import MembershipWriteForbidden

SETTING = "app.membership_service_write"
FLAG_TABLE = "accounts_membership_write_flag"

# Nesting depth of service_writes() in this thread/task.
_depth: ContextVar[int] = ContextVar("membership_service_writes_depth", default=0)


def _set_db_flag() -> None:
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT set_config(%s, txid_current()::text, true)", [SETTING])
        elif connection.vendor == "sqlite":
            cursor.execute(f"INSERT INTO {FLAG_TABLE} (id) VALUES (1)")  # noqa: S608
        else:
            raise NotImplementedError(f"No membership write flag for {connection.vendor}")


def _clear_db_flag() -> None:
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT set_config(%s, '', true)", [SETTING])
        else:
            cursor.execute(f"DELETE FROM {FLAG_TABLE}")  # noqa: S608


@contextmanager
def service_writes() -> Iterator[None]:
    depth = _depth.get()
    with transaction.atomic():
        if depth == 0:
            _set_db_flag()
        token = _depth.set(depth + 1)
        try:
            yield
        finally:
            _depth.reset(token)
        # Normal exit only (an exception skips this line; the atomic() rolls back and
        # that undoes the flag). A transaction already marked for rollback cannot run
        # SQL and is going to be rolled back anyway.
        if depth == 0 and not connection.needs_rollback:
            _clear_db_flag()


def require_service_write(operation: str) -> None:
    if _depth.get() == 0:
        raise MembershipWriteForbidden(
            f"Membership.{operation} is only allowed through accounts.services"
        )
