"""How long a transaction waits for a lock before it gives up."""

from __future__ import annotations

from django.db import OperationalError, connection

_LOCK_NOT_AVAILABLE = "55P03"  # PostgreSQL


def set_lock_timeout(milliseconds: int) -> None:
    """For the rest of the current transaction. SQLite, for local tests only, has no such limit."""
    if not connection.in_atomic_block:
        raise RuntimeError("set_lock_timeout() needs a transaction")
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, true)", [f"{milliseconds}ms"])


def is_lock_timeout(error: OperationalError) -> bool:
    return getattr(error.__cause__, "sqlstate", None) == _LOCK_NOT_AVAILABLE
