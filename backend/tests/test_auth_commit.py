"""S2-01: a failed login's audit event and counters are really committed (no test transaction)."""

from __future__ import annotations

from accounts.models import AuthThrottle, User
from audit.models import PlatformAuditEvent

from tests.auth_helpers import login


def test_failure_event_and_counters_are_really_committed(transactional_audit_db: None) -> None:
    """Real autocommit: nothing wraps the request, so what the view wrote is what is stored."""
    operator = User.objects.create_user("real@example.com", "pw-for-tests-only-1")
    response = login("ghost@example.com", "wrong")
    assert response.status_code == 401
    rows = list(
        PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).filter(
            event_type="auth.login_failed"
        )
    )
    assert len(rows) == 1
    assert rows[0].payload == {"reason": "invalid_credentials"}
    assert AuthThrottle.objects.filter(scope="login_account").count() == 1
