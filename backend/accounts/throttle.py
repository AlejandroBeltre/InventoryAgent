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
* S2-27: a row may carry a `subject_hash` (an HMAC of the account it is about), so every row
  of one account in a scope can be cleared at once (`clear_subject`) without knowing the
  other half of its key (the client network of a per account and IP lock). `refund` gives
  back one slot taken by an attempt that turned out to be correct (see accounts.lockout).
* Client addresses (`client_bucket`): IPv6 counts by its /64 network (AUTH_IPV6_PREFIX), the
  smallest block one subscriber usually gets, so one attacker cannot make 2^64 buckets. An
  address that does not parse is logged and counted in one shared bucket (fails closed).
"""

from __future__ import annotations

import ipaddress
import logging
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

logger = logging.getLogger(__name__)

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
    # The window the counted slot belongs to (allowed attempts only), for `refund`.
    window_started_at: datetime | None = None


def rule_for(scope: str) -> Rule:
    config: dict[str, Any] = settings.AUTH_THROTTLES[scope]  # KeyError = unknown scope: loud
    return Rule(limit=int(config["limit"]), window=int(config["window"]))


def key_hash(scope: str, identifier: str) -> str:
    return salted_hmac("accounts.throttle.key", f"{scope}\x00{identifier}").hexdigest()


def subject_hash(subject: str) -> str:
    """The HMAC that groups every row about one account (an email), whatever the scope."""
    return salted_hmac("accounts.throttle.subject", subject).hexdigest()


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


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Every client address that could not be parsed shares ONE bucket (S2-27 review F2): an
# unparseable value must never give each request a fresh bucket, which would silently disable
# the per-network lock and the per-IP limits. Each occurrence is logged as a warning.
UNPARSEABLE_BUCKET = "unparseable"


def parse_client_address(value: str) -> IPAddress | None:
    """The IP address in a client address value, or None when it is not one.

    Accepted forms, explicitly: a bare address (``192.0.2.1``, ``2001:db8::1``), IPv4 with a
    port (``192.0.2.1:8080``), and IPv6 in brackets with or without a port
    (``[2001:db8::1]:8080``, ``[2001:db8::1]``), because some proxies append the port. An
    IPv4-mapped IPv6 address (``::ffff:192.0.2.1``) is returned as its IPv4 address. Anything
    else (a host name, an empty value, a bad port) is None.
    """
    text = value.strip()
    host = text
    if text.startswith("["):
        end = text.find("]")
        rest = text[end + 1 :] if end > 0 else "x"
        if end < 0 or (rest and not (rest.startswith(":") and rest[1:].isdigit())):
            return None
        host = text[1:end]
    elif text.count(":") == 1:  # IPv4 with a port (a bare IPv6 address has 2+ colons)
        host, port = text.split(":")
        if not port.isdigit():
            return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if text.startswith("[") and not isinstance(ip, ipaddress.IPv6Address):
        return None  # brackets are only for IPv6
    return ip


def network_bucket(address: str) -> str:
    """The key a client address is counted under.

    IPv4: the address itself. IPv6: its /AUTH_IPV6_PREFIX network (64 by default), so the
    addresses one subscriber controls share one bucket. Forms with a port are parsed
    (`parse_client_address`). A value that is not an IP address (only possible when
    AUTH_TRUSTED_PROXY_COUNT is wrong, the proxy writes something unexpected, or REMOTE_ADDR is
    missing) is logged as a warning (without the value) and counted in the single shared
    UNPARSEABLE_BUCKET: it fails closed, never open.
    """
    ip = parse_client_address(address)
    if ip is None:
        logger.warning(
            "client address could not be parsed; counted in the shared bucket "
            "(check AUTH_TRUSTED_PROXY_COUNT and the proxy's X-Forwarded-For format)"
        )
        return UNPARSEABLE_BUCKET
    if isinstance(ip, ipaddress.IPv6Address):
        prefix = int(settings.AUTH_IPV6_PREFIX)
        return str(ipaddress.IPv6Network((ip, prefix), strict=False))
    return str(ip)


def client_bucket(request: HttpRequest) -> str:
    """`network_bucket(client_ip(request))`: what every per-IP limit counts by."""
    return network_bucket(client_ip(request))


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


def attempt(
    scope: str, identifier: str, *, lockout: int = 0, subject: str | None = None
) -> Verdict:
    """Take one attempt slot. Refused when the key is locked or the window is used up.

    With `lockout > 0` going over the limit locks the key for that many seconds;
    otherwise the key is simply refused until its window ends. `subject` (an account) is
    stored as an HMAC on a new row so `clear_subject` can find it later.
    """
    rule = rule_for(scope)
    now = timezone.now()
    row, created = AuthThrottle.objects.get_or_create(
        scope=scope,
        key_hash=key_hash(scope, identifier),
        defaults={
            "window_started_at": now,
            "count": 0,
            "updated_at": now,
            "subject_hash": subject_hash(subject) if subject is not None else "",
        },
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
        return Verdict(True, window_started_at=row.window_started_at)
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


def refund(scope: str, identifier: str, *, window_started_at: datetime | None) -> None:
    """Give back one slot taken by `attempt` in the window that started at
    `window_started_at` (from its Verdict). Nothing happens when that window has since been
    replaced, or the count is already 0: a refund never reaches into another window."""
    if window_started_at is None:
        return
    AuthThrottle.objects.filter(
        scope=scope,
        key_hash=key_hash(scope, identifier),
        window_started_at=window_started_at,
        count__gt=0,
    ).update(count=F("count") - 1, updated_at=timezone.now())


def clear_subject(scope: str, subject: str) -> int:
    """Forget the failures and lift the locks of EVERY row of `scope` about `subject` (all the
    client networks of one account). Returns how many rows were cleared."""
    now = timezone.now()
    return AuthThrottle.objects.filter(scope=scope, subject_hash=subject_hash(subject)).update(
        count=0, locked_until=None, window_started_at=now, updated_at=now
    )
