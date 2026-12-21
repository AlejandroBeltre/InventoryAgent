"""S2-02: real concurrency on PostgreSQL (skipped on SQLite, like the S2-01 races).

Each test makes two threads race for the same one-time value (a TOTP time step, a recovery code,
a login challenge, an enrolment) and requires exactly one winner. A monkeypatched sleep inside
the critical section forces the overlap, so the tests do not depend on luck.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from accounts import mfa, tokens, totp
from accounts.models import MfaCredential, MfaRecoveryCode, RefreshTokenRecord
from audit.models import AuditEvent
from django.db import close_old_connections, connection
from django.utils import timezone
from rest_framework.test import APIClient
from tenants.context import tenant_context

from tests.auth_helpers import bearer, login
from tests.harness.world import PASSWORD, World, build_world
from tests.mfa_helpers import code_for, enable_mfa

pytestmark = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="Row locking races need PostgreSQL; runs in CI."
)


def race(*jobs: Any) -> list[Any]:
    """Run the jobs together; return each result (an exception is returned, not raised)."""
    barrier = threading.Barrier(len(jobs))
    results: list[Any] = [None] * len(jobs)

    def wrap(i: int, job: Any) -> None:
        try:
            barrier.wait(10)
            results[i] = job()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            results[i] = exc
        finally:
            close_old_connections()

    threads = [threading.Thread(target=wrap, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


@pytest.fixture
def slow_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the credential row lock for a moment after the code check, so a rival must wait."""
    real = totp.match_step

    def slow(*args: Any, **kwargs: Any) -> int | None:
        step = real(*args, **kwargs)
        time.sleep(0.6)
        return step

    monkeypatch.setattr(totp, "match_step", slow)


def _step_up(access: str, code: str) -> Any:
    client = bearer(access)
    return client.post("/api/auth/mfa/step-up/", {"code": code}, format="json")


def _two_sessions(user: Any) -> tuple[str, str]:
    now = timezone.now()
    return (
        tokens.issue_token_pair(user, mfa_verified_at=now).access,
        tokens.issue_token_pair(user, mfa_verified_at=now).access,
    )


def test_one_totp_step_is_accepted_once_under_concurrency(
    transactional_audit_db: None, slow_match: None
) -> None:
    world = build_world()
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    one, two = _two_sessions(buyer)
    code = code_for(secret)
    results = race(lambda: _step_up(one, code), lambda: _step_up(two, code))
    assert sorted(r.status_code for r in results) == [200, 400]
    credential = MfaCredential.objects.get(user=buyer)
    assert credential.last_used_step is not None
    with tenant_context(world.a.tenant):
        ok = AuditEvent.objects.filter(event_type="mfa.step_up_succeeded").count()
        bad = AuditEvent.objects.filter(event_type="mfa.step_up_failed").count()
    assert (ok, bad) == (1, 1)


def test_one_recovery_code_is_accepted_once_under_concurrency(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world()
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    codes = mfa.regenerate_recovery_codes(buyer)
    one, two = _two_sessions(buyer)
    real = mfa._hash_recovery

    def slow(salt: str, code: str) -> str:
        time.sleep(0.05)  # widen the window between reading the rows and spending the code
        return real(salt, code)

    monkeypatch.setattr(mfa, "_hash_recovery", slow)
    results = race(lambda: _step_up(one, codes[0]), lambda: _step_up(two, codes[0]))
    assert sorted(r.status_code for r in results) == [200, 400]
    assert MfaRecoveryCode.objects.filter(user=buyer, used_at__isnull=False).count() == 1
    with tenant_context(world.a.tenant):
        used = AuditEvent.objects.filter(event_type="mfa.recovery_code_used")
        assert [e.payload for e in used] == [{"remaining": 9}]


def test_one_challenge_completes_one_login_under_concurrency(
    transactional_audit_db: None,
) -> None:
    world = build_world()
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    codes = mfa.regenerate_recovery_codes(buyer)
    challenge = login(buyer.email).json()["challenge"]

    def verify_with(code: str) -> Any:
        return APIClient().post(
            "/api/auth/mfa/verify/", {"challenge": challenge, "code": code}, format="json"
        )

    results = race(lambda: verify_with(code_for(secret)), lambda: verify_with(codes[0]))
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 401], [r.json() for r in results]
    assert RefreshTokenRecord.objects.filter(user=buyer).count() == 1
    loser = next(r for r in results if r.status_code == 401)
    assert loser.json()["code"] in {"mfa_challenge_invalid", "invalid_mfa_code"}
    with tenant_context(world.a.tenant):
        assert AuditEvent.objects.filter(event_type="auth.login_succeeded").count() == 1
        assert AuditEvent.objects.filter(event_type="mfa.verify_succeeded").count() == 1
    # If the recovery code lost the race its use was rolled back with the failed login.
    won_by_recovery = next(r for r in results if r.status_code == 200) is results[1]
    spent = MfaRecoveryCode.objects.filter(user=buyer, used_at__isnull=False).count()
    assert spent == (1 if won_by_recovery else 0)


def test_two_confirmations_of_one_enrolment_do_not_both_succeed(
    transactional_audit_db: None, slow_match: None
) -> None:
    world = build_world()
    buyer = world.a.users["buyer"]
    one, two = _two_sessions(buyer)
    begun = bearer(one).post("/api/auth/mfa/enroll/begin/", {"password": PASSWORD}, format="json")
    assert begun.status_code == 200
    code = code_for(begun.json()["secret"])

    def confirm(access: str) -> Any:
        return bearer(access).post("/api/auth/mfa/enroll/confirm/", {"code": code}, format="json")

    results = race(lambda: confirm(one), lambda: confirm(two))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert MfaRecoveryCode.objects.filter(user=buyer).count() == 10
    with tenant_context(world.a.tenant):
        assert AuditEvent.objects.filter(event_type="mfa.enroll_confirmed").count() == 1


def test_parallel_enrolment_starts_leave_one_pending_credential(
    transactional_audit_db: None,
) -> None:
    world = build_world()
    buyer = world.a.users["buyer"]
    one, two = _two_sessions(buyer)

    def begin(access: str) -> Any:
        return bearer(access).post(
            "/api/auth/mfa/enroll/begin/", {"password": PASSWORD}, format="json"
        )

    results = race(lambda: begin(one), lambda: begin(two))
    assert [r.status_code for r in results] == [200, 200]
    assert MfaCredential.objects.filter(user=buyer).count() == 1
    assert isinstance(world, World)
