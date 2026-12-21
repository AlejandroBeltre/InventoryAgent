"""S2-01 review F8 and F11: real concurrency on PostgreSQL (skipped on SQLite, like S2-16).

These need real commits and two database connections, so they use `transactional_audit_db`.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from accounts import tokens
from accounts.models import RefreshTokenRecord, User
from django.contrib.auth.tokens import default_token_generator
from django.db import close_old_connections, connection
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient

from tests.auth_helpers import REFRESH_HEADER, login

pytestmark = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="Row locking races need PostgreSQL; runs in CI."
)

PASSWORD = "Tr0ub4dor&3-horse-staple"  # noqa: S105


def run_in_threads(*jobs: Any) -> list[Any]:
    results: list[Any] = [None] * len(jobs)

    def wrap(i: int, job: Any) -> None:
        try:
            results[i] = job()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            results[i] = exc
        finally:
            close_old_connections()

    threads = [threading.Thread(target=wrap, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_f8_logout_racing_a_refresh_leaves_no_live_record(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    User.objects.create_user("race@example.com", "pw-for-tests-only-1")
    first = login("race@example.com", "pw-for-tests-only-1")
    refresh_token = first.cookies["refresh_token"].value
    access = first.json()["access_token"]
    inside_refresh = threading.Event()
    real_issue = tokens.issue_token_pair

    def slow_issue(*args: Any, **kwargs: Any) -> Any:
        pair = real_issue(*args, **kwargs)  # the new record exists, uncommitted
        inside_refresh.set()
        time.sleep(1.0)  # hold the transaction open while logout runs
        return pair

    monkeypatch.setattr(tokens, "issue_token_pair", slow_issue)

    def do_refresh() -> int:
        client = APIClient()
        client.cookies["refresh_token"] = refresh_token
        extra: dict[str, Any] = dict(REFRESH_HEADER)
        return int(client.post("/api/auth/token/refresh/", **extra).status_code)

    def do_logout() -> int:
        inside_refresh.wait(10)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        return int(client.post("/api/auth/token/logout/").status_code)

    refreshed, logged_out = run_in_threads(do_refresh, do_logout)
    assert refreshed == 200 and logged_out == 200
    assert not RefreshTokenRecord.objects.filter(revoked_at__isnull=True).exists()


def test_f11_two_parallel_reset_confirmations_do_not_both_succeed(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = User.objects.create_user("reset-race@example.com", "pw-for-tests-only-1")
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    inside = threading.Event()
    real = tokens.invalidate_all_tokens

    def slow(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        inside.set()
        time.sleep(1.0)  # the winner holds the user row lock while the loser waits

    monkeypatch.setattr(tokens, "invalidate_all_tokens", slow)

    def confirm(password: str, wait: bool) -> int:
        if wait:
            inside.wait(10)
        response = APIClient().post(
            "/api/auth/password/reset/confirm/",
            {"uid": uid, "token": token, "new_password": password},
            format="json",
        )
        return int(response.status_code)

    first, second = run_in_threads(
        lambda: confirm("First-Str0ng-Passw0rd!", False),
        lambda: confirm("Second-Str0ng-Passw0rd!", True),
    )
    assert sorted([first, second]) == [200, 400]
    user.refresh_from_db()
    winner = "First-Str0ng-Passw0rd!" if first == 200 else "Second-Str0ng-Passw0rd!"
    assert user.check_password(winner)
