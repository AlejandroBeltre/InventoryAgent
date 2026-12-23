"""S2-27 (S2-01 review F4): failed logins reach the audit log as one summary per window.

One `auth.login_failed` event per (account, reason, client network /24 or /48, window), written
after the window ends, with the count and the first and last failure times. Nothing about an
unknown email is stored. The audit log grows with distinct sources, not with attempts.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest
from accounts import login_failures, tasks
from accounts.models import LoginFailureWindow, User
from audit.payloads import PAYLOAD_KEYS

from tests.auth_helpers import login, platform_events, tenant_events
from tests.conftest import Clock
from tests.harness.world import PASSWORD, World

pytestmark = pytest.mark.django_db

ADMIN_A = "admin-a@example.com"
WINDOW = 900


@pytest.fixture(autouse=True)
def _aligned(clock: Clock) -> None:
    """Start every test 1 second into a fresh window, so a few minutes of failures share it."""
    from django.utils import timezone

    clock.advance(WINDOW - timezone.now().timestamp() % WINDOW + 1)


def _to_next_window(clock: Clock) -> None:
    clock.advance(WINDOW + 1)


def test_ip_prefix_is_truncated_never_a_full_address() -> None:
    assert login_failures.ip_prefix("203.0.113.77") == "203.0.113.0/24"
    assert login_failures.ip_prefix("2001:db8:1:2:3:4:5:6") == "2001:db8:1::/48"
    assert login_failures.ip_prefix("::ffff:203.0.113.77") == "203.0.113.0/24"
    assert login_failures.ip_prefix("raw-garbage") == "unknown"
    assert login_failures.ip_prefix("203.0.113.77:5555") == "203.0.113.0/24"
    assert login_failures.ip_prefix("[2001:db8:1:2::9]:443") == "2001:db8:1::/48"


def test_an_unknown_reason_is_refused() -> None:
    with pytest.raises(ValueError, match="reason"):
        login_failures.record(None, "free text", "203.0.113.7")
    assert login_failures.ip_prefix("") == "unknown"


def test_nothing_is_written_to_the_audit_log_until_the_window_ends(world: World) -> None:
    login("ghost@example.com", "wrong", REMOTE_ADDR="203.0.113.7")
    assert platform_events("auth.login_failed") == []
    assert LoginFailureWindow.objects.get().count == 1


def test_a_thousand_unknown_email_failures_write_one_event(world: World, clock: Clock) -> None:
    for i in range(1000):
        login_failures.record(None, "invalid_credentials", f"203.0.113.{i % 250}")
    _to_next_window(clock)
    assert tasks.flush_login_failures.delay().get() == 1
    (event,) = platform_events("auth.login_failed")
    assert event.payload["count"] == 1000
    assert event.payload["ip_prefix"] == "203.0.113.0/24"
    assert event.target_id == "" and event.actor_id is None
    assert LoginFailureWindow.objects.count() == 0  # summarised rows are deleted


def test_unknown_emails_through_the_api_are_bounded_and_identity_free(
    world: World, clock: Clock
) -> None:
    for i in range(40):  # 20 per address (the per-IP limit), two addresses in one /24
        login(f"random{i}@example.com", "wrong", REMOTE_ADDR=f"203.0.113.{1 + i % 2}")
    _to_next_window(clock)
    login_failures.flush_all()
    events = platform_events("auth.login_failed")
    assert len(events) == 1 and events[0].payload["count"] == 40
    blob = json.dumps([e.payload for e in events]).lower()
    assert "random" not in blob and "example" not in blob and "203.0.113.1" not in blob


def test_summary_payload_shape_and_times(world: World, clock: Clock) -> None:
    login(ADMIN_A, "wrong", REMOTE_ADDR="198.51.100.4")
    clock.advance(60)
    login(ADMIN_A, "wrong", REMOTE_ADDR="198.51.100.5")
    _to_next_window(clock)
    login_failures.flush_all()
    (event,) = tenant_events(world.a.tenant, "auth.login_failed")
    assert set(event.payload) == PAYLOAD_KEYS["auth.login_failed"]
    assert event.payload["reason"] == "invalid_credentials"
    assert event.payload["count"] == 2 and event.payload["ip_prefix"] == "198.51.100.0/24"
    first = datetime.fromisoformat(event.payload["first_failed_at"])
    last = datetime.fromisoformat(event.payload["last_failed_at"])
    assert 59 <= (last - first).total_seconds() <= 61
    assert event.target_id == str(world.a.users["admin"].pk)
    assert tenant_events(world.b.tenant, "auth.login_failed") == []


def test_separate_rows_per_account_reason_and_network(world: World, clock: Clock) -> None:
    User.objects.create_user("inactive@example.com", PASSWORD, is_active=False)
    login(ADMIN_A, "wrong", REMOTE_ADDR="198.51.100.1")
    login(ADMIN_A, "wrong", REMOTE_ADDR="198.51.101.1")  # another /24
    login("inactive@example.com", REMOTE_ADDR="198.51.100.1")
    login("ghost@example.com", "wrong", REMOTE_ADDR="198.51.100.1")
    _to_next_window(clock)
    login_failures.flush_all()
    tenant = tenant_events(world.a.tenant, "auth.login_failed")
    platform = platform_events("auth.login_failed")
    assert sorted(e.payload["ip_prefix"] for e in tenant) == ["198.51.100.0/24", "198.51.101.0/24"]
    assert sorted(e.payload["reason"] for e in platform) == ["invalid_credentials", "user_inactive"]


def test_a_later_failure_summarises_ended_windows_without_the_task(
    world: World, clock: Clock
) -> None:
    login("ghost@example.com", "wrong", REMOTE_ADDR="203.0.113.7")
    _to_next_window(clock)
    login("ghost@example.com", "wrong", REMOTE_ADDR="203.0.113.7")
    events = platform_events("auth.login_failed")
    assert len(events) == 1 and events[0].payload["count"] == 1
    assert LoginFailureWindow.objects.get().count == 1  # the new window, still open


def test_a_failure_on_a_vanished_row_is_counted_on_a_new_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row a failure found was summarised and deleted before its UPDATE: count it again."""
    login_failures.record(None, "invalid_credentials", "203.0.113.7")
    real_get_or_create = LoginFailureWindow.objects.get_or_create
    calls = {"n": 0}

    def vanish_once(*args: Any, **kwargs: Any) -> Any:
        row, created = real_get_or_create(*args, **kwargs)
        calls["n"] += 1
        if calls["n"] == 1:
            LoginFailureWindow.objects.filter(pk=row.pk).delete()
        return row, created

    monkeypatch.setattr(LoginFailureWindow.objects, "get_or_create", vanish_once)
    login_failures.record(None, "invalid_credentials", "203.0.113.7")
    assert calls["n"] == 2 and LoginFailureWindow.objects.get().count == 1


def test_a_row_that_keeps_vanishing_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    login_failures.record(None, "invalid_credentials", "203.0.113.7")
    real_get_or_create = LoginFailureWindow.objects.get_or_create

    def always_vanish(*args: Any, **kwargs: Any) -> Any:
        row, created = real_get_or_create(*args, **kwargs)
        LoginFailureWindow.objects.filter(pk=row.pk).delete()
        return row, False

    monkeypatch.setattr(LoginFailureWindow.objects, "get_or_create", always_vanish)
    with pytest.raises(login_failures.FailureNotCounted):
        login_failures.record(None, "invalid_credentials", "203.0.113.7")


def test_the_task_returns_an_explicit_count(world: World, clock: Clock) -> None:
    assert tasks.flush_login_failures.delay().get() == 0
    for n in range(3):
        login_failures.record(None, "invalid_credentials", f"198.51.{n}.1")
    _to_next_window(clock)
    assert tasks.flush_login_failures.delay().get() == 3
    assert tasks.flush_login_failures.delay().get() == 0


def test_the_flush_works_in_batches(world: World, clock: Clock, settings: Any) -> None:
    settings.AUTH_LOGIN_FAILURE_FLUSH_BATCH = 2
    for n in range(5):
        login_failures.record(None, "invalid_credentials", f"198.51.{n}.1")
    _to_next_window(clock)
    assert login_failures.flush() == 2
    assert login_failures.flush_all() == 3


def test_lock_events_are_still_written_at_once(world: World) -> None:
    for _ in range(5):
        login(ADMIN_A, "wrong", REMOTE_ADDR="198.51.100.1")
    assert len(tenant_events(world.a.tenant, "auth.account_locked")) == 1
    assert tenant_events(world.a.tenant, "auth.login_failed") == []  # window still open
