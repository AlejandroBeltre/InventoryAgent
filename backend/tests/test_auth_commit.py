"""S2-01 / S2-27: a failed login's counters and failure summary are really committed (no test
transaction)."""

from __future__ import annotations

from datetime import timedelta

from accounts import login_failures
from accounts.models import AuthThrottle, LoginFailureWindow, User
from audit.models import PlatformAuditEvent
from django.utils import timezone

from tests.auth_helpers import login


def test_failure_counters_and_summary_are_really_committed(transactional_audit_db: None) -> None:
    """Real autocommit: nothing wraps the request, so what the view wrote is what is stored."""
    operator = User.objects.create_user("real@example.com", "pw-for-tests-only-1")
    response = login("ghost@example.com", "wrong")
    assert response.status_code == 401
    assert AuthThrottle.objects.filter(scope="login_account").count() == 1
    assert AuthThrottle.objects.filter(scope="login_pair").count() == 1
    assert LoginFailureWindow.objects.get().count == 1
    assert login_failures.flush(timezone.now() + timedelta(seconds=901)) == 1
    rows = list(
        PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).filter(
            event_type="auth.login_failed"
        )
    )
    assert len(rows) == 1
    assert rows[0].payload["reason"] == "invalid_credentials" and rows[0].payload["count"] == 1
    assert LoginFailureWindow.objects.count() == 0
