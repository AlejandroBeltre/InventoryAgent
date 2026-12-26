"""S2-02: login with MFA, enrolment, recovery codes, step-up, disable, policy, challenge scope."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from accounts import mfa, services, tokens
from accounts.exceptions import ActorNotAdminError, NoChangeError
from accounts.models import (
    Membership,
    MfaChallenge,
    MfaCredential,
    MfaRecoveryCode,
    RefreshTokenRecord,
    User,
)
from audit.models import AuditEvent, PlatformAuditEvent
from django.urls import reverse
from rest_framework.test import APIClient
from tenants.context import tenant_context

from tests.auth_helpers import bearer, login, platform_events, post, refresh, tenant_events
from tests.harness.routes import enumerate_routes
from tests.harness.world import PASSWORD, World
from tests.mfa_helpers import (
    authed,
    begin_with_link,
    code_for,
    enable_mfa,
    login_with_mfa,
    mfa_post,
    verify,
)

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "a-brand-new-Passw0rd-xyz"  # noqa: S105 - test value


def _events(world: World, event_type: str) -> list[AuditEvent]:
    return tenant_events(world.a.tenant, event_type)


def _all_event_types(world: World) -> list[str]:
    with tenant_context(world.a.tenant):
        return [e.event_type for e in AuditEvent.objects.all()]


def _wrong_for(secret: str) -> str:
    return "000000" if code_for(secret) != "000000" else "111111"


def _enrol_with_codes(client: APIClient) -> tuple[str, list[str]]:
    begun = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()
    secret = begun["secret"]
    done = mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert done.status_code == 200, done.json()
    return secret, done.json()["recovery_codes"]


# ---- login -----------------------------


def test_a_user_without_mfa_who_is_not_required_logs_in_as_before(world: World) -> None:
    response = login(world.a.users["buyer"].email)
    assert response.status_code == 200 and "access_token" in response.json()


def test_login_with_mfa_stops_at_a_challenge_and_issues_no_token(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    response = login(buyer.email)
    body = response.json()
    assert response.status_code == 401 and body["code"] == "mfa_required"
    assert body["challenge"] and body["expires_in"] == 300
    assert "access_token" not in body and "refresh_token" not in response.cookies
    assert not RefreshTokenRecord.objects.filter(user=buyer).exists()
    assert [e.payload for e in _events(world, "mfa.challenge_issued")] == [{"purpose": "verify"}]
    assert _events(world, "auth.login_succeeded") == []


def test_a_wrong_password_never_reveals_mfa_state(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    wrong = login(buyer.email, "wrong-password-xx").json()
    unknown = login("ghost@example.com", "wrong-password-xx").json()
    assert wrong == unknown and wrong["code"] == "invalid_credentials"


def test_verify_with_a_valid_code_completes_the_login_once(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    response = login_with_mfa(buyer.email, PASSWORD, secret)
    body = response.json()
    assert response.status_code == 200 and body["token_type"] == "Bearer"  # noqa: S105
    assert body["user"]["email"] == buyer.email
    assert response.cookies["refresh_token"].value
    assert response["Cache-Control"] == "no-store"
    assert len(_events(world, "auth.login_succeeded")) == 1
    assert [e.payload for e in _events(world, "mfa.verify_succeeded")] == [{"method": "totp"}]
    assert _events(world, "mfa.verify_failed") == []
    assert RefreshTokenRecord.objects.get(user=buyer).mfa_verified_at is not None


def test_a_challenge_is_single_use(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    assert verify(challenge, code_for(secret)).status_code == 200
    again = verify(challenge, code_for(secret, 30))
    assert again.status_code == 401 and again.json()["code"] == "mfa_challenge_invalid"
    assert MfaChallenge.objects.get(user=buyer).consumed_at is not None


def test_a_wrong_code_issues_nothing_and_is_audited_without_the_code(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    response = verify(challenge, _wrong_for(secret))
    assert response.status_code == 401 and response.json()["code"] == "invalid_mfa_code"
    assert "access_token" not in response.json() and not response.cookies
    assert not RefreshTokenRecord.objects.filter(user=buyer).exists()
    events = _events(world, "mfa.verify_failed")
    assert [e.payload for e in events] == [{"reason": "invalid_code"}]
    assert _events(world, "auth.login_succeeded") == []
    assert _events(world, "mfa.verify_succeeded") == []
    # The challenge survives a wrong code: the next right code finishes the login.
    assert verify(challenge, code_for(secret)).status_code == 200


def test_correct_password_plus_wrong_codes_locks_the_account(world: World) -> None:
    """S2-01 review: wrong second factors count toward the same lockout as wrong passwords."""
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    wrong = _wrong_for(secret)
    seen = []
    for _ in range(8):
        response = verify(challenge, wrong)
        seen.append((response.status_code, response.json()["code"]))
        if response.status_code == 429:
            break
    assert seen[-1] == (429, "account_locked") and len(seen) <= 5
    # Locked means locked: the right code and the right password are both refused now.
    assert verify(challenge, code_for(secret)).status_code == 429
    assert login(buyer.email).status_code == 429
    assert len(_events(world, "auth.account_locked")) == 1
    assert not RefreshTokenRecord.objects.filter(user=buyer).exists()


def test_password_and_code_failures_share_one_counter(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    for _ in range(2):
        assert login(buyer.email, "wrong-password-xx").status_code == 401
    challenge = login(buyer.email).json()["challenge"]  # the third slot
    statuses = [verify(challenge, _wrong_for(secret)).status_code for _ in range(3)]
    assert statuses[-1] == 429


def test_the_per_ip_limit_applies_to_verify(world: World, settings: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    settings.AUTH_THROTTLES = {**settings.AUTH_THROTTLES, "mfa_ip": {"limit": 2, "window": 900}}
    challenge = login(buyer.email).json()["challenge"]
    assert verify(challenge, _wrong_for(secret)).status_code == 401
    assert verify(challenge, _wrong_for(secret)).status_code == 401
    blocked = verify(challenge, code_for(secret))
    assert blocked.status_code == 429 and blocked.json()["code"] == "rate_limited"


def test_a_malformed_code_is_a_validation_error_not_an_attempt(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    for bad in ("", "12345", "abcdef", "1234567", " 123456", "12 3456"):
        response = verify(challenge, bad)
        assert response.status_code == 400 and response.json()["code"] == "invalid_request", bad
    assert _events(world, "mfa.verify_failed") == []


def test_a_used_totp_step_cannot_be_replayed(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    code = code_for(secret)
    first = login(buyer.email).json()["challenge"]
    assert verify(first, code).status_code == 200
    second = login(buyer.email).json()["challenge"]
    replay = verify(second, code)
    assert replay.status_code == 401 and replay.json()["code"] == "invalid_mfa_code"
    assert [e.payload for e in _events(world, "mfa.verify_failed")] == [{"reason": "code_reused"}]
    clock.advance(30)  # the next step has a new code
    assert verify(second, code_for(secret)).status_code == 200


def test_the_drift_window_is_one_step_and_an_older_step_is_refused(
    world: World, clock: Any
) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    assert verify(challenge, code_for(secret, -90)).status_code == 401
    assert verify(challenge, code_for(secret, +90)).status_code == 401
    assert verify(challenge, code_for(secret, -30)).status_code == 200
    # A step newer than the accepted one still works.
    clock.advance(60)
    again = login(buyer.email).json()["challenge"]
    assert verify(again, code_for(secret, -30)).status_code == 200


def test_a_challenge_expires(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    clock.advance(301 + 5)
    response = verify(challenge, code_for(secret))
    assert response.status_code == 401 and response.json()["code"] == "mfa_challenge_expired"


def test_a_challenge_dies_with_a_deactivated_user(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    User.objects.filter(pk=buyer.pk).update(is_active=False)
    assert verify(challenge, code_for(secret)).json()["code"] == "mfa_challenge_invalid"


def test_a_challenge_is_cut_off_by_logout_everywhere_or_a_password_change(
    world: World, clock: Any
) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email).json()["challenge"]
    clock.advance(2)  # the cut-off has one-second granularity (S2-01)
    tokens.invalidate_all_tokens(buyer, "password_changed")
    assert verify(challenge, code_for(secret)).json()["code"] == "mfa_challenge_invalid"


@pytest.mark.parametrize("kind", ["access", "refresh", "garbage", "other_user"])
def test_only_a_verify_challenge_is_accepted_by_verify(world: World, kind: str) -> None:
    buyer, viewer = world.a.users["buyer"], world.a.users["viewer"]
    secret = enable_mfa(buyer)
    pair = tokens.issue_token_pair(buyer)
    token = {
        "access": pair.access,
        "refresh": pair.refresh,
        "garbage": "not.a.token",
        "other_user": tokens.issue_token_pair(viewer).access,
    }[kind]
    response = verify(token, code_for(secret))
    assert response.status_code == 401 and response.json()["code"] == "mfa_challenge_invalid"


def test_an_enrol_challenge_cannot_finish_a_verify(world: World) -> None:
    challenge = login(world.a.users["approver"].email).json()["challenge"]
    response = verify(challenge, "123456")
    assert response.status_code == 401 and response.json()["code"] == "mfa_challenge_invalid"


# ---- the challenge token reaches nothing else -----------------------------


def test_a_challenge_token_is_refused_by_every_ordinary_endpoint(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    verify_challenge = login(buyer.email).json()["challenge"]
    approver_challenge = login(world.a.users["approver"].email).json()["challenge"]
    ordinary = {
        "accounts:me",
        "accounts:logout",
        "accounts:password-change",
        "accounts:mfa-status",
        "accounts:mfa-step-up",
        "accounts:mfa-disable",
        "accounts:mfa-recovery-regenerate",
        "accounts:mfa-replace-begin",
        "accounts:mfa-replace-confirm",
    }
    checked = set()
    for token in (verify_challenge, approver_challenge):
        client = bearer(token)
        for route in enumerate_routes("config.urls"):
            if route.name not in ordinary:
                continue
            checked.add(route.name)
            for method in (client.get, client.post):
                response = method(reverse(route.name))
                assert response.status_code == 401, (route.name, response.status_code)
                assert response.json()["code"] == "token_invalid", route.name
    assert checked == ordinary


def test_the_verify_challenge_cannot_enrol_but_the_enrol_challenge_can(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    verify_challenge = login(buyer.email).json()["challenge"]
    for name in ("mfa-enroll-begin", "mfa-enroll-confirm"):
        assert mfa_post(bearer(verify_challenge), name, {"code": "123456"}).status_code == 401
    approver = world.a.users["approver"]
    enrol_challenge = login(approver.email).json()["challenge"]
    assert begin_with_link(bearer(enrol_challenge), approver).status_code == 200


def test_the_enrol_challenge_reaches_only_the_two_enrolment_endpoints(world: World) -> None:
    client = bearer(login(world.a.users["approver"].email).json()["challenge"])
    public = {
        "accounts:login",
        "accounts:token-refresh",
        "accounts:password-reset",
        "accounts:password-reset-confirm",
        "accounts:mfa-verify",
    }  # public views ignore the header altogether
    reachable = []
    for route in enumerate_routes("config.urls"):
        if route.name is None or not route.name.startswith("accounts:") or route.name in public:
            continue
        response = client.post(reverse(route.name), {"code": "000000"}, format="json")
        if response.status_code != 401:
            reachable.append(route.name)
    assert sorted(reachable) == ["accounts:mfa-enroll-begin", "accounts:mfa-enroll-confirm"]


# ---- recovery codes -----------------------------


def test_a_recovery_code_logs_in_once_and_is_audited(world: World) -> None:
    buyer = world.a.users["buyer"]
    _, codes = _enrol_with_codes(World.client_for(buyer))
    assert len(codes) == 10 and len(set(codes)) == 10
    challenge = login(buyer.email).json()["challenge"]
    assert verify(challenge, codes[0].lower()).status_code == 200  # case does not matter
    assert [e.payload for e in _events(world, "mfa.recovery_code_used")] == [{"remaining": 9}]
    assert [e.payload for e in _events(world, "mfa.verify_succeeded")] == [{"method": "recovery"}]
    again = login(buyer.email).json()["challenge"]
    refused = verify(again, codes[0])
    assert refused.status_code == 401 and refused.json()["code"] == "invalid_mfa_code"
    assert len(_events(world, "mfa.recovery_code_used")) == 1
    assert verify(again, codes[1].replace("-", "")).status_code == 200  # hyphens are optional


def test_recovery_codes_are_stored_only_as_salted_hashes(world: World) -> None:
    buyer = world.a.users["buyer"]
    _, codes = _enrol_with_codes(World.client_for(buyer))
    rows = list(MfaRecoveryCode.objects.filter(user=buyer))
    assert len(rows) == 10 and len({r.salt for r in rows}) == 10
    for row in rows:
        assert len(row.code_hash) == 64 and row.salt
        for code in codes:
            assert code not in row.code_hash and code.replace("-", "") not in row.code_hash


def test_regenerating_replaces_the_set_and_needs_a_fresh_proof(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    old = mfa.regenerate_recovery_codes(buyer)  # the first set, as an enrolment would have made
    clock.advance(6 * 60)  # the login proof is now older than the five-minute window
    stale = mfa_post(client, "mfa-recovery-regenerate")
    assert stale.status_code == 403 and stale.json()["code"] == "step_up_required"
    assert MfaRecoveryCode.objects.filter(user=buyer, used_at__isnull=True).count() == 10
    assert mfa_post(client, "mfa-step-up", {"code": code_for(secret)}).status_code == 200
    fresh = mfa_post(client, "mfa-recovery-regenerate")
    assert fresh.status_code == 200
    new = fresh.json()["recovery_codes"]
    assert len(new) == 10 and set(new).isdisjoint(old)
    assert MfaRecoveryCode.objects.filter(user=buyer).count() == 10
    clock.advance(30)
    challenge = login(buyer.email).json()["challenge"]
    assert verify(challenge, old[0]).status_code == 401  # the old set is dead
    assert verify(challenge, new[0]).status_code == 200
    payloads = [e.payload for e in _events(world, "mfa.recovery_codes_regenerated")]
    assert payloads == [{"codes_issued": 10}, {"codes_issued": 10}]


# ---- enrolment -----------------------------


def test_enrolment_is_two_phase_and_a_pending_secret_enables_nothing(world: World) -> None:
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    begun = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD})
    body = begun.json()
    assert begun.status_code == 200 and body["status"] == "pending"
    assert body["otpauth_uri"].startswith("otpauth://totp/")
    assert body["secret"] in body["otpauth_uri"]
    assert begun["Cache-Control"] == "no-store"
    status_ = client.get(reverse("accounts:mfa-status")).json()
    assert status_["enabled"] is False and status_["enrolment_pending"] is True
    assert login(buyer.email).status_code == 200  # a pending secret does not lock anybody out
    assert not mfa.is_enabled(buyer)
    assert [e.payload for e in _events(world, "mfa.enroll_started")] == [{}]


def test_enrolment_from_a_session_asks_for_the_password_again(world: World) -> None:
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    assert mfa_post(client, "mfa-enroll-begin").json()["code"] == "invalid_request"
    wrong = mfa_post(client, "mfa-enroll-begin", {"password": "not-the-password-1"})
    assert wrong.status_code == 400 and wrong.json()["code"] == "current_password_incorrect"
    assert not MfaCredential.objects.filter(user=buyer).exists()
    failed = _events(world, "mfa.enroll_failed")
    assert [e.payload for e in failed] == [{"reason": "invalid_password"}]


def test_repeated_wrong_passwords_at_enrolment_lock_that_path(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    last = None
    for _ in range(8):
        last = mfa_post(client, "mfa-enroll-begin", {"password": "not-the-password-1"})
        if last.status_code == 429:
            break
    assert last is not None and last.status_code == 429
    assert mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).status_code == 429


def test_confirm_activates_mfa_and_shows_recovery_codes_once(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    _, codes = _enrol_with_codes(client)
    assert mfa.is_enabled(buyer)
    status_ = client.get(reverse("accounts:mfa-status")).json()
    assert status_["enabled"] is True and status_["recovery_codes_remaining"] == 10
    assert status_["step_up"]["fresh"] is True  # proving the code just now counts as a proof
    assert [e.payload for e in _events(world, "mfa.enroll_confirmed")] == [
        {"codes_issued": 10, "with_link": False}
    ]
    clock.advance(30)
    assert login(buyer.email).json()["code"] == "mfa_required"
    assert all(len(code.replace("-", "")) == 16 for code in codes)


def test_a_wrong_confirmation_code_changes_nothing_and_is_counted(world: World) -> None:
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    secret = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    response = mfa_post(client, "mfa-enroll-confirm", {"code": _wrong_for(secret)})
    assert response.status_code == 400 and response.json()["code"] == "invalid_mfa_code"
    assert not mfa.is_enabled(buyer) and MfaRecoveryCode.objects.count() == 0
    failed = _events(world, "mfa.enroll_failed")
    assert [e.payload for e in failed] == [{"reason": "invalid_code"}]
    assert _events(world, "mfa.enroll_confirmed") == []


def test_confirm_takes_only_a_six_digit_code(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD})
    response = mfa_post(client, "mfa-enroll-confirm", {"code": "ABCD-EFGH-IJKL-MNOP"})
    assert response.status_code == 400 and response.json()["code"] == "invalid_request"


def test_begin_again_replaces_the_pending_secret_and_enabled_mfa_cannot_restart(
    world: World,
) -> None:
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    first = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    second = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    assert first != second and MfaCredential.objects.filter(user=buyer).count() == 1
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(first)}).status_code == 400
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(second)}).status_code == 200
    again = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD})
    assert again.status_code == 409 and again.json()["code"] == "mfa_already_enabled"
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(second)}).status_code == 409


def test_confirm_without_begin_is_a_conflict(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    response = mfa_post(client, "mfa-enroll-confirm", {"code": "123456"})
    assert response.status_code == 409 and response.json()["code"] == "mfa_no_pending_enrolment"


# ---- policy and forced enrolment -----------------------------


def test_policy_is_the_approver_and_admin_roles_and_the_tenant_setting(world: World) -> None:
    assert mfa.policy_for(world.a.users["approver"]) == mfa.Policy(True, "role_approver")
    assert mfa.policy_for(world.a.users["admin"]) == mfa.Policy(True, "role_admin")
    for role in ("buyer", "viewer"):
        assert mfa.policy_for(world.a.users[role]) == mfa.Policy(False, None)
    with tenant_context(world.a.tenant):
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
    for role in ("buyer", "viewer"):
        assert mfa.policy_for(world.a.users[role]) == mfa.Policy(True, "tenant_setting")
    assert mfa.policy_for(world.a.users["approver"]).reason == "role_approver"
    assert mfa.policy_for(world.b.users["buyer"]) == mfa.Policy(False, None)  # another tenant
    assert mfa.policy_for(world.no_membership) == mfa.Policy(False, None)


def test_the_elevated_approver_is_required_too(world: World) -> None:
    approver = world.a.users["approver"]
    with tenant_context(world.a.tenant):
        membership = Membership.objects.get(user=approver)
        services.set_can_approve_risky(
            actor=world.a.users["admin"], membership_id=membership.pk, value=True
        )
    assert mfa.policy_for(approver) == mfa.Policy(True, "role_approver")


def test_policy_is_read_from_the_database_at_each_login(world: World) -> None:
    buyer = world.a.users["buyer"]
    assert login(buyer.email).status_code == 200
    with tenant_context(world.a.tenant):
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
    assert login(buyer.email).json()["code"] == "mfa_enrollment_required"
    with tenant_context(world.a.tenant):
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=False)
    assert login(buyer.email).status_code == 200


def test_forced_enrolment_completes_the_login_and_returns_the_codes(
    world: World, clock: Any
) -> None:
    approver = world.a.users["approver"]
    first = login(approver.email)
    body = first.json()
    assert first.status_code == 401 and body["code"] == "mfa_enrollment_required"
    assert "access_token" not in body and not first.cookies
    assert [e.payload for e in _events(world, "mfa.challenge_issued")] == [{"purpose": "enroll"}]
    challenge = bearer(body["challenge"])
    begun = begin_with_link(challenge, approver)  # no password: it was just verified
    assert begun.status_code == 200
    secret = begun.json()["secret"]
    assert not RefreshTokenRecord.objects.filter(user=approver).exists()  # still no session
    done = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)})
    result = done.json()
    assert done.status_code == 200 and result["status"] == "enabled"
    assert len(result["recovery_codes"]) == 10 and result["access_token"]
    assert done.cookies["refresh_token"].value
    assert mfa.is_enabled(approver)
    session = bearer(result["access_token"])
    me = session.get(reverse("accounts:me"))
    assert me.status_code == 200 and me.json()["role"] == "approver"
    status_ = session.get(reverse("accounts:mfa-status")).json()
    assert status_["required"] is True and status_["required_reason"] == "role_approver"
    assert status_["step_up"]["fresh"] is True
    assert len(_events(world, "auth.login_succeeded")) == 1
    assert refresh(done.cookies["refresh_token"].value).status_code == 200
    clock.advance(30)  # the enrolment challenge was spent by the confirmation
    replay = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert replay.status_code == 401
    assert login(approver.email).json()["code"] == "mfa_required"


def test_a_wrong_code_at_forced_enrolment_counts_toward_the_lockout(world: World) -> None:
    approver = world.a.users["approver"]
    challenge = bearer(login(approver.email).json()["challenge"])
    secret = begin_with_link(challenge, approver).json()["secret"]
    last = None
    for _ in range(8):
        last = mfa_post(challenge, "mfa-enroll-confirm", {"code": _wrong_for(secret)})
        if last.status_code == 429:
            break
    assert last is not None and last.status_code == 429 and last.json()["code"] == "account_locked"
    assert not mfa.is_enabled(approver)
    assert not RefreshTokenRecord.objects.filter(user=approver).exists()


def test_the_enrol_challenge_stops_working_once_mfa_exists(world: World) -> None:
    approver = world.a.users["approver"]
    challenge = bearer(login(approver.email).json()["challenge"])
    enable_mfa(approver)  # enrolled elsewhere in the meantime
    response = mfa_post(challenge, "mfa-enroll-begin")
    assert response.status_code == 409 and response.json()["code"] == "mfa_already_enabled"


# ---- step-up -------------------------------------------------------------------------------------


def test_step_up_endpoint_stamps_this_login_only(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    one, _ = authed(buyer.email, PASSWORD, secret)
    clock.advance(30)
    two, _ = authed(buyer.email, PASSWORD, secret)
    clock.advance(6 * 60)
    status_url = reverse("accounts:mfa-status")
    assert one.get(status_url).json()["step_up"]["fresh"] is False
    clock.advance(30)
    done = mfa_post(one, "mfa-step-up", {"code": code_for(secret)})
    assert done.status_code == 200 and done.json()["status"] == "verified"
    assert one.get(status_url).json()["step_up"]["fresh"] is True
    assert two.get(status_url).json()["step_up"]["fresh"] is False
    assert [e.payload for e in _events(world, "mfa.step_up_succeeded")] == [{"method": "totp"}]


def test_step_up_without_mfa_is_a_conflict(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    response = mfa_post(client, "mfa-step-up", {"code": "123456"})
    assert response.status_code == 409 and response.json()["code"] == "mfa_not_enabled"


def test_step_up_wrong_codes_are_audited_counted_and_lock(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    wrong = _wrong_for(secret)
    first = mfa_post(client, "mfa-step-up", {"code": wrong})
    assert first.status_code == 400 and first.json()["code"] == "invalid_mfa_code"
    failed = _events(world, "mfa.step_up_failed")
    assert [e.payload for e in failed] == [{"reason": "invalid_code"}]
    last = first
    for _ in range(8):
        last = mfa_post(client, "mfa-step-up", {"code": wrong})
        if last.status_code == 429:
            break
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert _events(world, "mfa.step_up_succeeded") == []


def test_a_step_up_code_cannot_be_replayed(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    replay = mfa_post(client, "mfa-step-up", {"code": code_for(secret)})  # the step just spent
    assert replay.status_code == 400
    failed = _events(world, "mfa.step_up_failed")
    assert [e.payload for e in failed] == [{"reason": "code_reused"}]


def test_step_up_accepts_a_recovery_code_and_counts_it(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    codes = mfa.regenerate_recovery_codes(buyer)
    assert mfa_post(client, "mfa-step-up", {"code": codes[3]}).status_code == 200
    assert mfa_post(client, "mfa-step-up", {"code": codes[3]}).status_code == 400
    assert [e.payload for e in _events(world, "mfa.recovery_code_used")] == [{"remaining": 9}]


def test_the_stamp_survives_a_refresh_rotation(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    _, response = authed(buyer.email, PASSWORD, secret)
    rotated = refresh(response.cookies["refresh_token"].value)
    assert rotated.status_code == 200
    client = bearer(rotated.json()["access_token"])
    assert client.get(reverse("accounts:mfa-status")).json()["step_up"]["fresh"] is True


def test_password_change_needs_a_fresh_proof_when_mfa_is_on(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    clock.advance(6 * 60)
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    url = reverse("accounts:password-change")
    stale = client.post(url, body, format="json")
    assert stale.status_code == 403 and stale.json()["code"] == "step_up_required"
    assert User.objects.get(pk=buyer.pk).check_password(PASSWORD)
    clock.advance(30)
    assert mfa_post(client, "mfa-step-up", {"code": code_for(secret)}).status_code == 200
    ok = client.post(url, body, format="json")
    assert ok.status_code == 200
    status_url = reverse("accounts:mfa-status")
    assert bearer(ok.json()["access_token"]).get(status_url).json()["step_up"]["fresh"] is True


def test_password_change_is_unchanged_without_mfa(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert client.post(reverse("accounts:password-change"), body, format="json").status_code == 200


# ---- disable -----------------------------


def test_disable_needs_a_fresh_proof_and_clears_everything(world: World, clock: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    mfa.regenerate_recovery_codes(buyer)
    clock.advance(6 * 60)
    refused = mfa_post(client, "mfa-disable")
    assert refused.status_code == 403 and refused.json()["code"] == "step_up_required"
    assert mfa.is_enabled(buyer) and _events(world, "mfa.disabled") == []
    clock.advance(30)
    assert mfa_post(client, "mfa-step-up", {"code": code_for(secret)}).status_code == 200
    done = mfa_post(client, "mfa-disable")
    assert done.status_code == 200 and done.json()["status"] == "disabled"
    assert not MfaCredential.objects.filter(user=buyer).exists()
    assert not MfaRecoveryCode.objects.filter(user=buyer).exists()
    assert [e.payload for e in _events(world, "mfa.disabled")] == [{}]
    assert login(buyer.email).status_code == 200  # no challenge any more
    assert mfa_post(client, "mfa-disable").status_code == 403  # the proof went with the credential


def test_disable_is_refused_where_policy_requires_mfa(world: World, clock: Any) -> None:
    approver = world.a.users["approver"]
    secret = enable_mfa(approver)
    client, _ = authed(approver.email, PASSWORD, secret)
    response = mfa_post(client, "mfa-disable")  # the login proof is fresh
    assert response.status_code == 403 and response.json()["code"] == "mfa_required_by_policy"
    assert mfa.is_enabled(approver) and _events(world, "mfa.disabled") == []
    # The tenant setting protects ordinary users the same way.
    buyer = world.a.users["buyer"]
    buyer_secret = enable_mfa(buyer)
    clock.advance(30)
    buyer_client, _ = authed(buyer.email, PASSWORD, buyer_secret)
    with tenant_context(world.a.tenant):
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
    assert mfa_post(buyer_client, "mfa-disable").json()["code"] == "mfa_required_by_policy"


def test_disable_without_mfa_still_needs_proof_first(world: World) -> None:
    response = mfa_post(World.client_for(world.a.users["buyer"]), "mfa-disable")
    assert response.status_code == 403 and response.json()["code"] == "step_up_required"


# ---- status and scoping -----------------------------


def test_status_reports_policy_and_freshness(world: World) -> None:
    client = World.client_for(world.a.users["approver"])
    body = client.get(reverse("accounts:mfa-status")).json()
    assert body == {
        "enabled": False,
        "enrolment_pending": False,
        "required": True,
        "required_reason": "role_approver",
        "recovery_codes_remaining": 0,
        "step_up": {"fresh": False, "max_age_minutes": 5},
    }


def test_mfa_endpoints_refuse_anonymous_callers_and_tenantless_users(world: World) -> None:
    names = (
        "mfa-status",
        "mfa-step-up",
        "mfa-disable",
        "mfa-recovery-regenerate",
        "mfa-enroll-begin",
        "mfa-enroll-confirm",
        "mfa-replace-begin",
        "mfa-replace-confirm",
    )
    for name in names:
        assert post(APIClient(), name).status_code in (401, 403), name
        assert post(World.client_for(world.no_membership), name).status_code == 403, name
    assert APIClient().get(reverse("accounts:mfa-status")).status_code in (401, 403)


def test_a_user_only_ever_sees_and_changes_their_own_mfa_state(world: World) -> None:
    theirs = world.b.users["buyer"]
    enable_mfa(theirs)
    body = World.client_for(world.a.users["buyer"]).get(reverse("accounts:mfa-status")).json()
    assert body["enabled"] is False
    admin_a = World.client_for(world.a.users["admin"])
    assert mfa_post(admin_a, "mfa-step-up", {"code": "123456"}).status_code == 409  # own state
    assert MfaCredential.objects.filter(user=theirs, confirmed_at__isnull=False).exists()


# ---- the tenant setting service -----------------------------


def test_only_an_admin_of_the_tenant_can_change_the_setting_and_it_is_audited(
    world: World,
) -> None:
    with tenant_context(world.a.tenant):
        for role in ("buyer", "viewer", "approver"):
            with pytest.raises(ActorNotAdminError):
                services.set_require_mfa_for_all(actor=world.a.users[role], value=True)
        with pytest.raises(ActorNotAdminError):  # an admin of ANOTHER tenant
            services.set_require_mfa_for_all(actor=world.b.users["admin"], value=True)
    world.a.tenant.refresh_from_db()
    assert world.a.tenant.require_mfa_for_all is False
    assert _events(world, "tenant.mfa_policy_changed") == []
    with tenant_context(world.a.tenant):
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
        with pytest.raises(NoChangeError):
            services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
    world.a.tenant.refresh_from_db()
    assert world.a.tenant.require_mfa_for_all is True
    events = _events(world, "tenant.mfa_policy_changed")
    assert len(events) == 1 and events[0].payload["after"] == {"require_mfa_for_all": True}
    world.b.tenant.refresh_from_db()
    assert world.b.tenant.require_mfa_for_all is False


# ---- secrets are never logged or audited -----------------------------


def test_no_secret_code_or_hash_reaches_the_audit_logs_or_the_application_log(
    world: World, caplog: pytest.LogCaptureFixture, clock: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    secret, codes = _enrol_with_codes(client)
    clock.advance(30)
    challenge = login(buyer.email).json()["challenge"]
    verify(challenge, codes[0])
    clock.advance(30)
    mfa_post(client, "mfa-step-up", {"code": code_for(secret)})
    mfa_post(client, "mfa-step-up", {"code": "000000"})
    forbidden = [secret, challenge, *codes, *(c.replace("-", "") for c in codes)]
    forbidden += [r.code_hash for r in MfaRecoveryCode.objects.all()]
    forbidden += [r.salt for r in MfaRecoveryCode.objects.all()]
    forbidden += [MfaCredential.objects.get(user=buyer).secret_encrypted]
    with tenant_context(world.a.tenant):
        dumps = [str(e.payload) + e.event_type + e.target_id for e in AuditEvent.objects.all()]
    operator = User.objects.create_user("reader@example.com", "pw-for-tests-only-1")
    dumps += [
        str(e.payload)
        for e in PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    ]
    dumps.append(caplog.text)
    blob = "\n".join(dumps)
    for value in forbidden:
        assert value not in blob
    assert "otpauth" not in blob


def test_a_members_mfa_events_live_in_their_tenant_log(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    login(buyer.email)
    assert "mfa.challenge_issued" in _all_event_types(world)
    assert platform_events("mfa.challenge_issued") == []


def test_a_tenantless_users_mfa_events_go_to_the_platform_log(world: World) -> None:
    user = world.no_membership
    secret = enable_mfa(user)
    challenge = login(user.email).json()["challenge"]
    assert verify(challenge, code_for(secret)).status_code == 200
    assert [e.payload for e in platform_events("mfa.challenge_issued")] == [{"purpose": "verify"}]
    assert [e.payload for e in platform_events("mfa.verify_succeeded")] == [{"method": "totp"}]
