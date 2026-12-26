"""S2-20 (S2-02 finding F12): the user row lock versus refresh, on PostgreSQL.

Lock order of accounts/ (accounts/locking.py): user row FOR NO KEY UPDATE first, then token
rows. `rotate_refresh` locks a family's token rows and then inserts the new record, which takes
FOR KEY SHARE on the user row. With FOR UPDATE on the user row an MFA or password writer
deadlocked against it (finding F12). Each test below races such a writer against refreshes of
another family of the same user, 30 times, with a fresh user per iteration.

To make the overlap certain instead of lucky, `issue_token_pair` waits 0.15 s before inserting
(the refresh then holds its token row locks while the writer takes the user row and asks for
the token rows). Each thread has its own connection (closed in a `finally`).

Every iteration requires: no thread raised (a raw OperationalError or DeadlockDetected would
surface as an exception through the test client), no thread hung, and every response is one of
the typed outcomes the endpoint already defines.

Skipped on SQLite (no row locks) with a visible reason; the guard test fails when CI is set and
the database is not PostgreSQL.
"""

from __future__ import annotations

import itertools
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from accounts import mfa, services, tokens
from accounts._write_guard import service_writes
from accounts.models import (
    Membership,
    MfaChallenge,
    MfaCredential,
    MfaRecoveryCode,
    RefreshTokenRecord,
    User,
)
from django.contrib.auth.tokens import default_token_generator
from django.db import close_old_connections, connection
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.auth_helpers import REFRESH_HEADER, bearer, login
from tests.harness.world import PASSWORD
from tests.membership_helpers import member
from tests.mfa_helpers import code_for, enable_mfa, link_token

IS_POSTGRES = connection.vendor == "postgresql"
requires_postgres = pytest.mark.skipif(
    not IS_POSTGRES,
    reason="S2-20 needs PostgreSQL row locks (SELECT ... FOR NO KEY UPDATE); runs in CI.",
)
ITERATIONS = 30
NEW_PASSWORD = "An0ther-Str0ng-Passw0rd!"  # noqa: S105

_counter = itertools.count(1)


def test_ci_runs_the_lock_order_races_on_postgres() -> None:
    """The race tests are skipped on SQLite; CI must never silently fall back to it."""
    if os.environ.get("CI"):
        assert connection.vendor == "postgresql"


def _ip() -> str:
    n = next(_counter)
    return f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}"  # a fresh address: no throttle


_tenant: list[Tenant] = []


def _user() -> User:
    """A fresh buyer (MFA not required by policy) in one tenant shared by the test."""
    if not _tenant:
        _tenant.append(Tenant.objects.create(name="Lock race", slug="lock-race"))
    user = User.objects.create_user(f"lockrace{next(_counter)}@example.com", PASSWORD)
    member(user, _tenant[0], "buyer")
    return user


@pytest.fixture(autouse=True)
def _forget_tenant() -> Any:
    _tenant.clear()  # the database is rebuilt after each test, so the tenant is gone
    yield
    _tenant.clear()


def _session(user: User, *, proof: bool = False) -> tokens.TokenPair:
    return tokens.issue_token_pair(user, mfa_verified_at=timezone.now() if proof else None)


def _refresh(cookie: str) -> Any:
    client = APIClient()
    client.cookies["refresh_token"] = cookie
    extra: dict[str, Any] = {**REFRESH_HEADER, "REMOTE_ADDR": _ip()}
    return client.post(reverse("accounts:token-refresh"), **extra)


def _race(*jobs: Callable[[], Any]) -> list[Any]:
    """Run the jobs together on their own connections. An exception is returned, not raised."""
    barrier = threading.Barrier(len(jobs))
    results: list[Any] = [None] * len(jobs)
    done = [False] * len(jobs)

    def wrap(i: int, job: Callable[[], Any]) -> None:
        try:
            barrier.wait(10)
            results[i] = job()
            done[i] = True
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            results[i] = exc
            done[i] = True
        finally:
            close_old_connections()

    threads = [threading.Thread(target=wrap, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert all(done), "a thread is still running after 60 s: a hang or a lock that never ended"
    return results


def _no_raw_errors(results: list[Any]) -> None:
    errors = [r for r in results if isinstance(r, BaseException)]
    assert not errors, f"a raw error surfaced: {[repr(e) for e in errors]}"


def _code(response: Any) -> str | None:
    body = response.json()
    return str(body["code"]) if isinstance(body, dict) and "code" in body else None


@pytest.fixture
def slow_insert(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the refresh's token row locks for a moment before it inserts the new record."""
    real = tokens.issue_token_pair

    def slow(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.15)
        return real(*args, **kwargs)

    monkeypatch.setattr(tokens, "issue_token_pair", slow)


def _begin(user: User) -> str:
    return mfa.begin_enrolment(user).secret


def _confirm(access: str, secret: str) -> Any:
    client = bearer(access)
    return client.post(
        reverse("accounts:mfa-enroll-confirm"),
        {"code": code_for(secret)},
        format="json",
        REMOTE_ADDR=_ip(),
    )


# The typed refusals of a refresh that enrolment or a password change just ended.
ENROL_REFUSALS = {"token_revoked", "mfa_required_relogin"}


def _check_refresh_after_enrol(response: Any) -> None:
    if response.status_code != 200:
        assert response.status_code == 401 and _code(response) in ENROL_REFUSALS, response.json()


@requires_postgres
def test_enrolment_confirm_versus_refresh(transactional_audit_db: None, slow_insert: None) -> None:
    def once() -> None:
        user = _user()
        old = _session(user)  # a login that predates MFA
        mine = _session(user)
        secret = _begin(user)
        results = _race(lambda: _confirm(mine.access, secret), lambda: _refresh(old.refresh))
        _no_raw_errors(results)
        confirmed, refreshed = results
        assert confirmed.status_code == 200, confirmed.json()
        _check_refresh_after_enrol(refreshed)
        assert MfaCredential.objects.get(user=user).confirmed_at is not None
        live = RefreshTokenRecord.objects.filter(user=user, revoked_at__isnull=True)
        assert {r.family_id for r in live} == {mine.family_id}  # the old login did not survive

    for _ in range(ITERATIONS):
        once()


@requires_postgres
def test_enrolment_confirm_versus_refresh_versus_login(
    transactional_audit_db: None, slow_insert: None
) -> None:
    def once() -> None:
        user = _user()
        old = _session(user)
        mine = _session(user)
        secret = _begin(user)
        results = _race(
            lambda: _confirm(mine.access, secret),
            lambda: _refresh(old.refresh),
            lambda: login(user.email, PASSWORD, REMOTE_ADDR=_ip()),
        )
        _no_raw_errors(results)
        confirmed, refreshed, logged_in = results
        assert confirmed.status_code == 200, confirmed.json()
        _check_refresh_after_enrol(refreshed)
        if logged_in.status_code != 200:  # the login ran after MFA was enabled: the 2nd step
            assert logged_in.status_code == 401 and _code(logged_in) == "mfa_required"

    for _ in range(ITERATIONS):
        once()


@requires_postgres
def test_disable_versus_refresh(transactional_audit_db: None, slow_insert: None) -> None:
    def once() -> None:
        user = _user()
        enable_mfa(user)
        mine = _session(user, proof=True)  # fresh proof, so disable is allowed
        other = _session(user, proof=True)
        results = _race(
            lambda: bearer(mine.access).post(
                reverse("accounts:mfa-disable"), format="json", REMOTE_ADDR=_ip()
            ),
            lambda: _refresh(other.refresh),
        )
        _no_raw_errors(results)
        disabled, refreshed = results
        assert disabled.status_code == 200, disabled.json()
        assert refreshed.status_code == 200, refreshed.json()
        assert not MfaCredential.objects.filter(user=user).exists()
        assert not RefreshTokenRecord.objects.filter(
            user=user, revoked_at__isnull=True, mfa_verified_at__isnull=False
        ).exists()  # the stamps were cleared on every live record, including the rotated-in one

    for _ in range(ITERATIONS):
        once()


@requires_postgres
def test_password_change_versus_refresh(transactional_audit_db: None, slow_insert: None) -> None:
    def once() -> None:
        user = _user()
        mine = _session(user)
        other = _session(user)
        results = _race(
            lambda: bearer(mine.access).post(
                reverse("accounts:password-change"),
                {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                format="json",
                REMOTE_ADDR=_ip(),
            ),
            lambda: _refresh(other.refresh),
        )
        _no_raw_errors(results)
        changed, refreshed = results
        assert changed.status_code == 200, changed.json()
        if refreshed.status_code != 200:
            # Existing typed outcomes for a login ended by the password change.
            assert refreshed.status_code == 401
            assert _code(refreshed) in {"token_invalid", "token_reuse_detected"}
        live = RefreshTokenRecord.objects.filter(user=user, revoked_at__isnull=True)
        assert live.count() == 1  # only the login the change itself issued

    for _ in range(ITERATIONS):
        once()


@requires_postgres
def test_password_reset_confirm_versus_refresh(
    transactional_audit_db: None, slow_insert: None
) -> None:
    def once() -> None:
        user = _user()
        other = _session(user)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        results = _race(
            lambda: APIClient().post(
                reverse("accounts:password-reset-confirm"),
                {"uid": uid, "token": token, "new_password": NEW_PASSWORD},
                format="json",
                REMOTE_ADDR=_ip(),
            ),
            lambda: _refresh(other.refresh),
        )
        _no_raw_errors(results)
        reset, refreshed = results
        assert reset.status_code == 200, reset.json()
        if refreshed.status_code != 200:
            assert refreshed.status_code == 401
            assert _code(refreshed) in {"token_invalid", "token_reuse_detected"}
        assert not RefreshTokenRecord.objects.filter(user=user, revoked_at__isnull=True).exists()

    for _ in range(ITERATIONS):
        once()


# ---- S2-20 review F1: the second login step (mfa/verify) versus the MFA writers -------------
# `mfa/verify` used to lock the credential or recovery rows and only then update the user row
# (`last_login`), the opposite of `mfa.disable` and `regenerate_recovery_codes`.


def _verify(user: User, code: str) -> Any:
    challenge, _seconds = mfa.issue_challenge(user, MfaChallenge.VERIFY)
    return APIClient().post(
        reverse("accounts:mfa-verify"),
        {"challenge": challenge, "code": code},
        format="json",
        REMOTE_ADDR=_ip(),
    )


@pytest.fixture
def code_checked(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Set once `check_code` has locked the credential or recovery rows; the verify then
    pauses 0.2 s, so a writer that starts at that moment must take the user row meanwhile."""
    event = threading.Event()
    real = mfa.check_code

    def slow(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        event.set()
        time.sleep(0.2)
        return result

    monkeypatch.setattr(mfa, "check_code", slow)
    return event


def _after(event: threading.Event, job: Callable[[], Any]) -> Callable[[], Any]:
    def run() -> Any:
        assert event.wait(10), "the verify never reached its code check"
        return job()

    return run


def _verify_outcome(response: Any) -> None:
    if response.status_code != 200:
        assert response.status_code == 401 and _code(response) == "invalid_mfa_code", (
            response.json()
        )


@requires_postgres
def test_disable_versus_verify_with_a_totp_code(
    transactional_audit_db: None, code_checked: threading.Event
) -> None:
    def once() -> None:
        code_checked.clear()
        user = _user()
        secret = enable_mfa(user)
        mine = _session(user, proof=True)
        results = _race(
            _after(
                code_checked,
                lambda: bearer(mine.access).post(
                    reverse("accounts:mfa-disable"), format="json", REMOTE_ADDR=_ip()
                ),
            ),
            lambda: _verify(user, code_for(secret)),
        )
        _no_raw_errors(results)
        disabled, verified = results
        assert disabled.status_code == 200, disabled.json()
        _verify_outcome(verified)
        assert not MfaCredential.objects.filter(user=user).exists()

    for _ in range(ITERATIONS):
        once()


@requires_postgres
def test_regenerate_versus_verify_with_a_recovery_code(
    transactional_audit_db: None, code_checked: threading.Event
) -> None:
    def once() -> None:
        code_checked.clear()
        user = _user()
        enable_mfa(user)
        old_codes = mfa.regenerate_recovery_codes(user)
        mine = _session(user, proof=True)
        results = _race(
            _after(
                code_checked,
                lambda: bearer(mine.access).post(
                    reverse("accounts:mfa-recovery-regenerate"), format="json", REMOTE_ADDR=_ip()
                ),
            ),
            lambda: _verify(user, old_codes[0]),
        )
        _no_raw_errors(results)
        regenerated, verified = results
        assert regenerated.status_code == 200, regenerated.json()
        _verify_outcome(verified)
        assert MfaRecoveryCode.objects.filter(user=user).count() == 10

    for _ in range(ITERATIONS):
        once()


@requires_postgres
def test_verify_versus_verify_of_the_same_code_has_one_winner(
    transactional_audit_db: None, slow_insert: None
) -> None:
    def once() -> None:
        user = _user()
        secret = enable_mfa(user)
        code = code_for(secret)
        results = _race(lambda: _verify(user, code), lambda: _verify(user, code))
        _no_raw_errors(results)
        assert sorted(r.status_code for r in results) == [200, 401], [r.json() for r in results]
        _verify_outcome(next(r for r in results if r.status_code != 200))

    for _ in range(ITERATIONS):
        once()


# ---- S2-26: replacing the authenticator and the administrator's reset -----------


def _link_begin(user: User) -> tuple[APIClient, str]:
    """An approver-style enrolment waiting for its code: (challenge client, secret)."""
    challenge, _seconds = mfa.issue_challenge(user, MfaChallenge.ENROLL)
    return bearer(challenge), mfa.begin_enrolment(user, link_token(user)).secret


@requires_postgres
def test_replacement_confirm_versus_refresh(
    transactional_audit_db: None, slow_insert: None
) -> None:
    def once() -> None:
        user = _user()
        enable_mfa(user)
        mine, other = _session(user, proof=True), _session(user, proof=True)
        secret = mfa.begin_replacement(user).secret
        results = _race(
            lambda: bearer(mine.access).post(
                reverse("accounts:mfa-replace-confirm"),
                {"code": code_for(secret)},
                format="json",
                REMOTE_ADDR=_ip(),
            ),
            lambda: _refresh(other.refresh),
        )
        _no_raw_errors(results)
        replaced, refreshed = results
        assert replaced.status_code == 200, replaced.json()
        _check_refresh_after_enrol(refreshed)
        live = RefreshTokenRecord.objects.filter(user=user, revoked_at__isnull=True)
        assert {r.family_id for r in live} == {mine.family_id}

    for _ in range(10):
        once()


@requires_postgres
def test_admin_reset_versus_refresh_leaves_no_session(
    transactional_audit_db: None, slow_insert: None
) -> None:
    def once() -> None:
        admin, user = _user(), _user()
        with tenant_context(_tenant[0]), service_writes():
            Membership.objects.filter(user=admin).update(role="admin")
            target = Membership.objects.get(user=user).pk
        enable_mfa(user)
        session = _session(user, proof=True)

        def reset() -> Any:
            with tenant_context(_tenant[0]):
                return services.reset_member_mfa(actor=admin, membership_id=target)

        results = _race(reset, lambda: _refresh(session.refresh))
        _no_raw_errors(results)
        assert not MfaCredential.objects.filter(user=user).exists()
        assert not RefreshTokenRecord.objects.filter(user=user, revoked_at__isnull=True).exists()

    for _ in range(10):
        once()


@requires_postgres
def test_admin_reset_or_new_link_versus_enrolment_confirm(transactional_audit_db: None) -> None:
    """Whichever wins, the account never ends up enrolled through a link that was replaced."""

    def once() -> None:
        admin, user = _user(), _user()
        with tenant_context(_tenant[0]), service_writes():
            Membership.objects.filter(user=admin).update(role="admin")
            Membership.objects.filter(user=user).update(role="approver")
            target = Membership.objects.get(user=user).pk
        client, secret = _link_begin(user)

        def new_link() -> Any:
            try:
                with tenant_context(_tenant[0]):
                    return services.issue_mfa_enrolment_link(actor=admin, membership_id=target)
            except mfa.MfaAlreadyEnabled:
                return "already_enabled"

        results = _race(
            new_link,
            lambda: client.post(
                reverse("accounts:mfa-enroll-confirm"),
                {"code": code_for(secret)},
                format="json",
                REMOTE_ADDR=_ip(),
            ),
        )
        _no_raw_errors(results)
        issued, confirmed = results
        if confirmed.status_code == 200:
            assert issued == "already_enabled"
        else:
            assert _code(confirmed) == "mfa_enrolment_link_invalid"
            assert not mfa.is_enabled(user)

    for _ in range(10):
        once()


@requires_postgres
@pytest.mark.parametrize("kind", ["totp", "recovery"])
def test_admin_reset_versus_step_up(
    transactional_audit_db: None, code_checked: threading.Event, kind: str
) -> None:
    """S2-26 review F2: step-up locks the credential and then a token row; the reset locks tokens
    and then the credential. Both take the user row first, so neither deadlocks."""

    def once() -> None:
        code_checked.clear()
        admin, user = _user(), _user()
        with tenant_context(_tenant[0]), service_writes():
            Membership.objects.filter(user=admin).update(role="admin")
            target = Membership.objects.get(user=user).pk
        secret = enable_mfa(user)
        code = mfa.regenerate_recovery_codes(user)[0] if kind == "recovery" else code_for(secret)
        session = _session(user, proof=True)

        def reset() -> Any:
            assert code_checked.wait(10)
            with tenant_context(_tenant[0]):
                return services.reset_member_mfa(actor=admin, membership_id=target)

        def step_up() -> Any:
            return bearer(session.access).post(
                reverse("accounts:mfa-step-up"), {"code": code}, format="json", REMOTE_ADDR=_ip()
            )

        results = _race(step_up, reset)
        _no_raw_errors(results)
        assert results[0].status_code == 200, results[0].json()
        assert not MfaCredential.objects.filter(user=user).exists()
        assert not RefreshTokenRecord.objects.filter(user=user, revoked_at__isnull=True).exists()

    for _ in range(8):
        once()


@requires_postgres
@pytest.mark.parametrize("first", ["promotion", "confirm"])
def test_promotion_versus_a_self_made_enrolment(transactional_audit_db: None, first: str) -> None:
    """S2-26 review F1: whichever commits first, no approver keeps MFA set up without a link."""

    def once() -> None:
        admin, user = _user(), _user()
        with tenant_context(_tenant[0]), service_writes():
            Membership.objects.filter(user=admin).update(role="admin")
            target = Membership.objects.get(user=user).pk
        code = code_for(mfa.begin_enrolment(user).secret)

        def promote() -> Any:
            time.sleep(0.02 if first == "confirm" else 0)
            with tenant_context(_tenant[0]):
                return services.change_role(actor=admin, membership_id=target, role="approver")

        def confirm() -> Any:
            time.sleep(0.02 if first == "promotion" else 0)
            try:
                return mfa.confirm_enrolment(user, code)
            except mfa.MfaEnrolmentLinkRequired:
                return None

        _no_raw_errors(_race(promote, confirm))
        with tenant_context(_tenant[0]):
            assert Membership.objects.get(user=user).role == "approver"
        assert not mfa.is_enabled(user)

    for _ in range(8):
        once()
