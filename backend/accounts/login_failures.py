"""Failed password logins, summarised per window before they reach the audit log (S2-27).

S2-01 review F4: one immutable audit row per failed login let anyone grow a table nobody can
prune (random unknown emails, many addresses). Instead:

* `record` adds the failure to a mutable counter row (models.LoginFailureWindow) keyed by
  (account, reason, client network, fixed window). The account is the user id, or 0 for an
  email that matches no account: nothing about an unknown email is stored, not even a hash.
  The network is `ip_prefix`: IPv4 /24, IPv6 /48 (a prefix, never a full address, because the
  audit log can never be erased), or "unknown" when the address does not parse.
* Once a window has ended its row becomes ONE `auth.login_failed` event (count, first and
  last failure time, prefix, reason; tenant log for a member, platform log otherwise) and the
  row is deleted, in one transaction (`flush`). So the audit log grows with the number of
  (account, network) pairs per window, not with the number of attempts.
* `flush` runs at the end of every `record` (a small batch) and from the Celery task
  `accounts.flush_login_failures`, every 5 minutes (CELERY_BEAT_SCHEDULE), so a quiet system
  still summarises its last windows when the task runs.
* Lock order (accounts/locking.py): counter rows are rank 3. `flush` locks them (row locks
  that skip rows already locked, so two sweeps never wait for each other or summarise a
  row twice), reads the users without locking them and inserts the events.
  Nothing here locks a user row.
* A failure that lands on a row being summarised (its UPDATE finds the row deleted) is counted
  again on a new row, which the next sweep summarises: a count is never lost.

Lock events: for a real account `auth.account_locked` is still written at once by the views
(bounded by the number of users, and what an investigator needs first). For an email that
matches no account the lock is counted here instead (reasons locked_account_ip and
locked_account, S2-27 review F1), so rotating random emails cannot grow the platform log.
"""

from __future__ import annotations

import ipaddress
import logging
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.db.models.functions import Greatest, Least
from django.utils import timezone

from . import throttle
from .audit_events import emit
from .models import LoginFailureWindow, User

logger = logging.getLogger(__name__)

UNKNOWN_PREFIX = "unknown"
_RETRIES = 3


class FailureNotCounted(RuntimeError):
    """The counter row vanished on every retry. Raised (loud), never ignored."""


def ip_prefix(address: str) -> str:
    """The network an address is reported under: IPv4 /24, IPv6 /48, or "unknown".

    Parsed with the same rules as the lock buckets (`throttle.parse_client_address`: ports and
    brackets accepted explicitly, IPv4-mapped IPv6 reported as IPv4)."""
    ip = throttle.parse_client_address(address)
    if ip is None:
        return UNKNOWN_PREFIX
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.IPv6Network((ip, 48), strict=False))
    return str(ipaddress.IPv4Network((ip, 24), strict=False))


def window_of(now: datetime) -> tuple[datetime, datetime]:
    """The fixed window (aligned to the epoch) that contains `now`: (start, end)."""
    seconds = int(settings.AUTH_LOGIN_FAILURE_WINDOW_SECONDS)
    start_ts = int(now.timestamp()) // seconds * seconds
    start = datetime.fromtimestamp(start_ts, tz=UTC)
    return start, start + timedelta(seconds=seconds)


# What a row counts. Failed logins: invalid_credentials, user_inactive. Lock events for an
# email that matches no account (S2-27 review F1): locked_account_ip (the per-network lock was
# put on), locked_account (the account-wide ceiling was put on). Locks of real accounts are
# still written at once (accounts.views.note_locks); they are bounded by the number of users.
REASONS = frozenset({"invalid_credentials", "user_inactive", "locked_account_ip", "locked_account"})


def record(user: User | None, reason: str, address: str) -> None:
    """Count one failed login (or one lock of an unknown email). `user` is the account the
    email matched, or None."""
    if reason not in REASONS:
        raise ValueError(f"unknown login failure reason {reason!r}")
    now = timezone.now()
    start, end = window_of(now)
    key = {
        "user_id": user.pk if user is not None else 0,
        "reason": reason,
        "ip_prefix": ip_prefix(address),
        "window_started_at": start,
    }
    for _ in range(_RETRIES):
        try:
            row, created = LoginFailureWindow.objects.get_or_create(
                **key,
                defaults={
                    "window_ends_at": end,
                    "count": 1,
                    "first_failed_at": now,
                    "last_failed_at": now,
                },
            )
        except IntegrityError:
            # A parallel insert won, then a sweep deleted that row before Django re-read it
            # (S2-27 review F7). Try again: the next round creates or finds the row.
            continue
        if created:
            break
        changed = LoginFailureWindow.objects.filter(pk=row.pk).update(
            count=F("count") + 1,
            first_failed_at=Least(F("first_failed_at"), now),
            last_failed_at=Greatest(F("last_failed_at"), now),
        )
        if changed == 1:
            break
    else:
        raise FailureNotCounted("a failed login could not be counted")
    flush(now)


def flush(now: datetime | None = None, limit: int | None = None) -> int:
    """Summarise up to `limit` ended windows into audit events. Returns how many."""
    moment = now if now is not None else timezone.now()
    batch = int(limit if limit is not None else settings.AUTH_LOGIN_FAILURE_FLUSH_BATCH)
    with transaction.atomic():
        rows = list(
            LoginFailureWindow.objects.select_for_update(skip_locked=True)
            .filter(window_ends_at__lte=moment)
            .order_by("window_ends_at", "pk")[:batch]
        )
        if not rows:
            return 0
        users = {
            u.pk: u for u in User.objects.filter(pk__in={r.user_id for r in rows if r.user_id})
        }
        for row in rows:
            user = users.get(row.user_id)
            if row.user_id and user is None:
                logger.warning("login failure summary for a user id that no longer exists")
            emit(
                "auth.login_failed",
                user=user,
                payload={
                    "reason": row.reason,
                    "count": row.count,
                    "ip_prefix": row.ip_prefix,
                    "first_failed_at": row.first_failed_at.isoformat(),
                    "last_failed_at": row.last_failed_at.isoformat(),
                },
            )
        LoginFailureWindow.objects.filter(pk__in=[r.pk for r in rows]).delete()
    return len(rows)


def flush_all(now: datetime | None = None, max_batches: int = 100) -> int:
    """Summarise every ended window, batch by batch (at most `max_batches`)."""
    total = 0
    batch = int(settings.AUTH_LOGIN_FAILURE_FLUSH_BATCH)
    for _ in range(max_batches):
        done = flush(now, batch)
        total += done
        if done < batch:
            break
    return total
