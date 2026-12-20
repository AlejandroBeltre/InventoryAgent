"""Private switch that lets only accounts.services write Membership rows.

Membership.save(), delete() and the write methods of its queryset raise
MembershipWriteForbidden unless this flag is set. The flag lives in a ContextVar,
so it is per thread and per task, and `service_writes()` always resets it.
Importing this module outside accounts/ is banned by the hardening tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from .exceptions import MembershipWriteForbidden

_allowed: ContextVar[bool] = ContextVar("membership_service_writes", default=False)


@contextmanager
def service_writes() -> Iterator[None]:
    token = _allowed.set(True)
    try:
        yield
    finally:
        _allowed.reset(token)


def require_service_write(operation: str) -> None:
    if not _allowed.get():
        raise MembershipWriteForbidden(
            f"Membership.{operation} is only allowed through accounts.services"
        )
