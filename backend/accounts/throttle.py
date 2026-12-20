"""Rate limiting and lockout, stored in the database (see models.AuthThrottle).

Design (S2-01):

* An attempt is COUNTED BEFORE the password is checked (`attempt`), atomically, with an
  F() increment. Parallel guesses therefore each take their own slot: at most `limit`
  of them are ever verified in a window, which closes the check-then-act race.
* A success calls `clear`; a failure calls `register_failure`, which locks the key for
  `lockout` seconds once `limit` attempts have been used (a conditional UPDATE, so exactly
  one caller sees `just_locked`).
* Keys are HMACs of the identifier (never the identifier). The key does not depend on
  whether the account exists, so a known and an unknown email behave identically.
* A locked key refuses EVERY attempt, including one with the right password. The window
  restarts only when it has fully elapsed or the lock has passed.
* Do not call these inside `transaction.atomic()` in production code: a rollback would
  undo the counts and give the attacker the attempts back.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db.models import F, Q
from django.http import HttpRequest
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import AuthThrottle

_STALE_AFTER = timedelta(hours=24)
_PURGE_BATCH = 100


@dataclass(frozen=True)
class Rule:
    limit: int  # attempts allowed per window
    window: int  # seconds


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    retry_after: int = 0  # seconds, when refused
    locked: bool = False  # refused because the key is locked (not just rate limited)
    just_locked: bool = False  # this very call put the lock on


def rule_for(scope: str) -> Rule:
    config: dict[str, Any] = settings.AUTH_THROTTLES[scope]  # KeyError = unknown scope: loud
    return Rule(limit=int(config["limit"]), window=int(config["window"]))


def key_hash(scope: str, identifier: str) -> str:
    return salted_hmac("accounts.throttle.key", f"{scope}\x00{identifier}").hexdigest()


def client_ip(request: HttpRequest) -> str:
    """The caller address used for per-IP limits.

    With AUTH_TRUSTED_PROXY_COUNT = N > 0 the N-th entry from the RIGHT of X-Forwarded-For
    is used (entries further left are client-supplied and spoofable). With 0, REMOTE_ADDR.
    """
    hops = int(settings.AUTH_TRUSTED_PROXY_COUNT)
    if hops > 0:
        parts = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")]
        parts = [p for p in parts if p]
        if len(parts) >= hops:
            return str(parts[-hops])
    remote: str = request.META.get("REMOTE_ADDR") or "unknown"
    return remote


def _seconds_until(moment: datetime, now: datetime) -> int:
    return max(1, math.ceil((moment - now).total_seconds()))


def _purge_stale(now: datetime) -> None:
    ids = list(
        AuthThrottle.objects.filter(updated_at__lt=now - _STALE_AFTER).values_list("pk", flat=True)[
            :_PURGE_BATCH
        ]
    )
    if ids:
        AuthThrottle.objects.filter(pk__in=ids).delete()


def _lock(pk: int, now: datetime, lockout: int) -> bool:
    """Put the lock on unless one is active. True for exactly one concurrent caller."""
    changed = (
        AuthThrottle.objects.filter(pk=pk)
        .filter(Q(locked_until__isnull=True) | Q(locked_until__lte=now))
        .update(locked_until=now + timedelta(seconds=lockout), updated_at=now)
    )
    return changed == 1


def attempt(scope: str, identifier: str, *, lockout: int = 0) -> Verdict:
    """Take one attempt slot. Refused when the key is locked or the window is used up.

    With `lockout > 0` going over the limit locks the key for that many seconds;
    otherwise the key is simply refused until its window ends.
    """
    rule = rule_for(scope)
    now = timezone.now()
    row, created = AuthThrottle.objects.get_or_create(
        scope=scope,
        key_hash=key_hash(scope, identifier),
        defaults={"window_started_at": now, "count": 0, "updated_at": now},
    )
    if created:
        _purge_stale(now)
    if row.locked_until is not None and row.locked_until > now:
        return Verdict(False, _seconds_until(row.locked_until, now), locked=True)
    stale = Q(window_started_at__lt=now - timedelta(seconds=rule.window)) | Q(locked_until__lte=now)
    AuthThrottle.objects.filter(pk=row.pk).filter(stale).update(
        window_started_at=now, count=0, locked_until=None, updated_at=now
    )
    AuthThrottle.objects.filter(pk=row.pk).update(count=F("count") + 1, updated_at=now)
    row = AuthThrottle.objects.get(pk=row.pk)
    if row.count <= rule.limit:
        return Verdict(True)
    if lockout > 0:
        just_locked = _lock(row.pk, now, lockout)
        return Verdict(False, lockout, locked=True, just_locked=just_locked)
    window_end = row.window_started_at + timedelta(seconds=rule.window)
    return Verdict(False, _seconds_until(window_end, now))


def register_failure(scope: str, identifier: str, *, lockout: int) -> Verdict:
    """After a failed check: lock the key when its attempts are used up.

    Returns `just_locked=True` (and locked) for the one call that sets the lock, so the
    caller can answer `account_locked` at once and record the event once.
    """
    rule = rule_for(scope)
    now = timezone.now()
    row = AuthThrottle.objects.filter(scope=scope, key_hash=key_hash(scope, identifier)).first()
    if row is None or row.count < rule.limit:
        return Verdict(True)
    if _lock(row.pk, now, lockout):
        return Verdict(False, lockout, locked=True, just_locked=True)
    return Verdict(False, lockout, locked=True)


def clear(scope: str, identifier: str) -> None:
    """After a success: forget the failures for this key."""
    now = timezone.now()
    AuthThrottle.objects.filter(scope=scope, key_hash=key_hash(scope, identifier)).update(
        count=0, locked_until=None, window_started_at=now, updated_at=now
    )
