"""S2-27: the per (account, network) lock, the account-wide ceiling and the failed-login
counters under real concurrency on PostgreSQL (two or more connections, real commits).

Skipped on SQLite with a visible reason; the guard test fails when CI is set and the database is
not PostgreSQL. Uses `transactional_audit_db` (see tests/conftest.py).
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

import pytest
from accounts import login_failures
from accounts.models import LoginFailureWindow, User
from audit.models import PlatformAuditEvent
from django.conf import settings
from django.db import close_old_connections, connection
from django.test import override_settings

from tests.auth_helpers import login

requires_postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="Row locking races need PostgreSQL; runs in CI."
)

PASSWORD = "Tr0ub4dor&3-horse-staple"  # noqa: S105
EMAIL = "lockrace@example.com"


def test_ci_runs_the_lockout_races_on_postgres() -> None:
    if os.environ.get("CI"):
        assert connection.vendor == "postgresql"


def _parallel(jobs: list[Any]) -> list[Any]:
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
    assert not any(t.is_alive() for t in threads), "a thread hung"
    assert not any(isinstance(r, BaseException) for r in results), results
    return results


def _locks(scope: str) -> int:
    operator = User.objects.create_user(f"reader-{scope}@example.com", "pw-for-tests-only-1")
    platform = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).filter(
        event_type="auth.account_locked"
    )
    return sum(1 for e in platform if e.payload["scope"] == scope)


def _wrong(ip: str) -> Any:
    def job() -> tuple[int, str]:
        response = login(EMAIL, "wrong", REMOTE_ADDR=ip)
        return response.status_code, response.json()["code"]

    return job


@requires_postgres
def test_parallel_guesses_from_one_address_get_at_most_the_pair_limit(
    transactional_audit_db: None,
) -> None:
    User.objects.create_user(EMAIL, PASSWORD)  # no tenant: events go to the platform log
    results = _parallel([_wrong("198.51.100.1") for _ in range(12)])
    checked = [r for r in results if r == (401, "invalid_credentials")]
    refused = [r for r in results if r == (429, "account_locked")]
    assert len(checked) + len(refused) == 12
    assert len(checked) <= 4  # at most 5 passwords verified; the 5th failure answers 429
    assert _locks("account_ip") == 1 and _locks("account") == 0
    assert login(EMAIL, PASSWORD, REMOTE_ADDR="198.51.100.2").status_code == 200


@requires_postgres
def test_parallel_guesses_from_many_addresses_stop_at_the_ceiling(
    transactional_audit_db: None,
) -> None:
    User.objects.create_user(EMAIL, PASSWORD)
    with override_settings(
        AUTH_THROTTLES={
            **settings.AUTH_THROTTLES,
            "login_pair": {"limit": 5, "window": 900},
            "login_account": {"limit": 8, "window": 900},
        }
    ):
        results = _parallel([_wrong(f"198.51.100.{n}") for n in range(1, 25)])
        verified = [r for r in results if r[0] == 401]
        assert len(verified) <= 7  # at most 8 passwords verified; the 8th failure answers 429
        assert all(r in {(401, "invalid_credentials"), (429, "account_locked")} for r in results)
        assert _locks("account") == 1
        fresh = login(EMAIL, PASSWORD, REMOTE_ADDR="203.0.113.250")
        assert fresh.status_code == 429 and fresh.json()["code"] == "account_locked"


@requires_postgres
def test_parallel_failures_and_sweeps_never_lose_or_double_count(
    transactional_audit_db: None,
) -> None:
    """Writers add to the same counter row while sweeps summarise ended windows: the counts in
    the events plus the counts still in open rows equal the failures recorded."""
    with override_settings(AUTH_LOGIN_FAILURE_WINDOW_SECONDS=1):

        def writer() -> int:
            for _ in range(40):
                login_failures.record(None, "invalid_credentials", "203.0.113.9")
            return 40

        def sweeper() -> int:
            return sum(login_failures.flush_all() for _ in range(40))

        _parallel([writer, writer, writer, sweeper, sweeper])
        time.sleep(1.1)
        login_failures.flush_all()
    operator = User.objects.create_user("reader@example.com", "pw-for-tests-only-1")
    events = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).filter(
        event_type="auth.login_failed"
    )
    assert sum(e.payload["count"] for e in events) == 120
    assert LoginFailureWindow.objects.count() == 0
