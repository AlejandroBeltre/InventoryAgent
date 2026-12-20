"""Optional correlation id, held in a ContextVar like the current tenant.

A request or Celery task wraps its work in `correlation_scope(id)`; every event
recorded inside picks the id up, so the events of one action can be grouped.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_correlation_id: ContextVar[str | None] = ContextVar("audit_correlation_id", default=None)


def get_correlation_id() -> str | None:
    return _correlation_id.get()


@contextmanager
def correlation_scope(correlation_id: str | None) -> Iterator[None]:
    token = _correlation_id.set(correlation_id)
    try:
        yield
    finally:
        _correlation_id.reset(token)


# Private write gate: only record_event opens it. AuditEvent.save()/save_base() refuse
# to insert unless it is open, so no alias, manager chain or get_model() route can
# build an event without going through the service's validation.
_write_allowed: ContextVar[bool] = ContextVar("audit_write_allowed", default=False)


def is_write_allowed() -> bool:
    return _write_allowed.get()


@contextmanager
def _allow_write() -> Iterator[None]:
    token = _write_allowed.set(True)
    try:
        yield
    finally:
        _write_allowed.reset(token)


# Separate gate for PlatformAuditEvent: opening the tenant audit gate must not open this one.
_platform_write_allowed: ContextVar[bool] = ContextVar(
    "audit_platform_write_allowed", default=False
)


def is_platform_write_allowed() -> bool:
    return _platform_write_allowed.get()


@contextmanager
def _allow_platform_write() -> Iterator[None]:
    token = _platform_write_allowed.set(True)
    try:
        yield
    finally:
        _platform_write_allowed.reset(token)
