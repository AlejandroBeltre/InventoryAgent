"""S2-26: protected first enrolment (one-time link), replacing an authenticator, admin reset."""

from __future__ import annotations

import io
import logging
from typing import Any

import pytest
from accounts import enrolment_links, mfa, services, views
from accounts.exceptions import MemberInactiveError
from accounts.models import (
    Membership,
    MfaCredential,
    MfaEnrolmentLink,
    MfaRecoveryCode,
    RefreshTokenRecord,
    User,
)
from audit.models import AuditEvent
from cryptography.fernet import Fernet
from django.contrib.auth.tokens import default_token_generator
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient
from tenants.context import tenant_context

from tests.auth_helpers import bearer, login, platform_events, refresh, tenant_events
from tests.harness.world import PASSWORD, Side, World
from tests.mfa_helpers import (
    authed,
    begin_with_link,
    code_for,
    enable_mfa,
    link_token,
    login_with_mfa,
    mfa_post,
    verify,
)

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "a-brand-new-Passw0rd-xyz"  # noqa: S105 - test value
LINK = "members:mfa-enrolment-link"
RESET = "members:mfa-reset"


def _membership_id(side: Side, role: str) -> int:
    with tenant_context(side.tenant):
        return int(Membership.objects.get(user=side.users[role]).pk)


def _act(client: APIClient, name: str, membership_id: int, password: str = PASSWORD) -> Any:
    url = reverse(name, kwargs={"membership_id": membership_id})
    return client.post(url, {"password": password}, format="json")


def _admin(world: World) -> APIClient:
    """An administrator who signed in with MFA (which the role requires)."""
    if not mfa.is_enabled(world.a.users["admin"]):
        enable_mfa(world.a.users["admin"])
    return World.client_for(world.a.users["admin"])


def _token(response: Any) -> str:
    assert response.status_code == 200, response.json()
    return str(response.json()["enrolment_url"].split("#token=")[1])


def _challenge(user: User) -> APIClient:
    body = login(user.email).json()
    assert body["code"] == "mfa_enrollment_required", body
    return bearer(body["challenge"])


def _begin(client: APIClient, token: str) -> Any:
    return mfa_post(client, "mfa-enroll-begin", {"enrolment_link": token})


def _payloads(world: World, event_type: str) -> list[Any]:
    return [e.payload for e in tenant_events(world.a.tenant, event_type)]


def _links(user: User) -> list[MfaEnrolmentLink]:
    with tenant_context(user.get_active_tenant()):
        return list(MfaEnrolmentLink.objects.filter(user=user).order_by("pk"))


# ---- the enrolment link --------------------------------------------------------------------------


def test_the_password_alone_no_longer_enrols_a_user_policy_requires(world: World) -> None:
    """S2-02 review F3: the attacker who knows an approver's password gets no secret."""
    approver = world.a.users["approver"]
    response = mfa_post(_challenge(approver), "mfa-enroll-begin")
    assert response.status_code == 403
    assert response.json()["code"] == "mfa_enrolment_link_required"
    assert "secret" not in response.json()
    assert _payloads(world, "mfa.enroll_failed") == [{"reason": "link_required"}]
    assert not MfaCredential.objects.filter(user=approver).exists()


def test_an_admin_issues_a_link_that_enrols_the_member_once(world: World, clock: Any) -> None:
    approver = world.a.users["approver"]
    issued = _act(_admin(world), LINK, _membership_id(world.a, "approver"))
    token = _token(issued)
    assert issued["Cache-Control"] == "no-store"
    assert issued.json()["enrolment_url"].split("#")[0].endswith("/mfa-setup")
    challenge = _challenge(approver)
    begun = _begin(challenge, token)
    assert begun.status_code == 200, begun.json()
    done = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(begun.json()["secret"])})
    assert done.status_code == 200 and done.json()["access_token"]
    assert mfa.is_enabled(approver)
    (link,) = _links(approver)
    assert link.used_at is not None and link.revoked_at is None
    (event,) = tenant_events(world.a.tenant, "mfa.enrolment_link_issued")
    assert event.payload == {} and event.actor_id == world.a.users["admin"].pk
    assert event.target_id == str(approver.pk)
    # Spent: once the MFA is gone again, the same link enrols nobody.
    MfaCredential.objects.filter(user=approver).delete()
    clock.advance(2)
    again = _begin(_challenge(approver), token)
    assert again.status_code == 400 and again.json()["code"] == "mfa_enrolment_link_invalid"


def test_only_a_hash_of_the_link_is_stored(world: World) -> None:
    approver = world.a.users["approver"]
    token = link_token(approver)
    (link,) = _links(approver)
    assert len(token) >= 43 and len(link.token_hash) == 64
    assert token not in str(vars(link))


def test_a_new_link_ends_the_previous_one(world: World) -> None:
    approver, admin = world.a.users["approver"], _admin(world)
    member_id = _membership_id(world.a, "approver")
    first, second = (_token(_act(admin, LINK, member_id)) for _ in range(2))
    challenge = _challenge(approver)
    assert _begin(challenge, first).json()["code"] == "mfa_enrolment_link_invalid"
    assert _begin(challenge, second).status_code == 200


def test_a_link_expires_also_between_begin_and_confirm(world: World, clock: Any) -> None:
    approver = world.a.users["approver"]
    token = link_token(approver)
    clock.advance(24 * 3600 - 60)
    challenge = _challenge(approver)
    secret = _begin(challenge, token).json()["secret"]
    clock.advance(90)
    late = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert late.status_code == 400 and late.json()["code"] == "mfa_enrolment_link_invalid"
    assert not mfa.is_enabled(approver)
    assert not RefreshTokenRecord.objects.filter(user=approver).exists()
    assert _begin(challenge, token).json()["code"] == "mfa_enrolment_link_invalid"


def test_a_link_replaced_between_begin_and_confirm_cannot_finish(world: World) -> None:
    approver = world.a.users["approver"]
    challenge = _challenge(approver)
    secret = begin_with_link(challenge, approver).json()["secret"]
    link_token(approver)  # the administrator issued another one
    late = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert late.json()["code"] == "mfa_enrolment_link_invalid"
    assert not mfa.is_enabled(approver)


def test_a_link_works_only_for_its_user(world: World) -> None:
    token = link_token(world.a.users["buyer"])
    for side in (world.a, world.b):
        refused = _begin(_challenge(side.users["approver"]), token)
        assert refused.json()["code"] == "mfa_enrolment_link_invalid"


def test_a_link_dies_with_the_membership_that_it_was_issued_under(world: World) -> None:
    """The link belongs to the tenant: the same person in another tenant cannot use it."""
    approver = world.a.users["approver"]
    token = link_token(approver)
    with tenant_context(world.a.tenant):
        services.remove_membership(
            actor=world.a.users["admin"], membership_id=_membership_id(world.a, "approver")
        )
    with tenant_context(world.b.tenant):
        services.create_membership(actor=world.b.users["admin"], user=approver, role="approver")
    refused = _begin(_challenge(approver), token)
    assert refused.json()["code"] == "mfa_enrolment_link_invalid"


def test_a_secret_started_without_a_link_cannot_be_confirmed_after_a_promotion(
    world: World,
) -> None:
    """The attacker prepares a pending secret while the account is a viewer, then waits."""
    viewer = world.a.users["viewer"]
    session = World.client_for(viewer)
    secret = mfa_post(session, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    with tenant_context(world.a.tenant):
        services.change_role(
            actor=world.a.users["admin"],
            membership_id=_membership_id(world.a, "viewer"),
            role="approver",
        )
    old = mfa_post(session, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert old.status_code == 401  # the promotion ended the old session (re-review R1)
    client = _challenge(viewer)
    response = mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert response.status_code == 403
    assert response.json()["code"] == "mfa_enrolment_link_required"
    begin = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD})
    assert begin.json()["code"] == "mfa_enrolment_link_required"
    assert not mfa.is_enabled(viewer)


def test_enrolling_by_choice_needs_no_link_and_ends_an_open_one(world: World) -> None:
    buyer = world.a.users["buyer"]
    link_token(buyer)
    client = World.client_for(buyer)
    secret = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    done = mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert done.status_code == 200
    (link,) = _links(buyer)
    assert link.used_at is None and link.revoked_at is not None


def test_a_given_link_is_checked_even_when_none_is_needed(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    body = {"password": PASSWORD, "enrolment_link": "not-a-link"}
    response = mfa_post(client, "mfa-enroll-begin", body)
    assert response.json()["code"] == "mfa_enrolment_link_invalid"


def test_wrong_links_are_audited_counted_and_lock(world: World) -> None:
    approver = world.a.users["approver"]
    challenge = _challenge(approver)
    seen = [_begin(challenge, f"guess-{i}").json()["code"] for i in range(5)]
    assert seen[0] == "mfa_enrolment_link_invalid" and seen[-1] == "account_locked"
    failed = _payloads(world, "mfa.enroll_failed")
    assert failed and all(p == {"reason": "invalid_link"} for p in failed)


def test_the_database_allows_one_open_link_per_user(world: World) -> None:
    approver = world.a.users["approver"]
    link_token(approver)
    (link,) = _links(approver)
    with (
        tenant_context(world.a.tenant),
        pytest.raises(IntegrityError),
        transaction.atomic(),
    ):
        MfaEnrolmentLink.objects.create(
            user=approver,
            token_hash="0" * 64,
            created_at=link.created_at,
            expires_at=link.expires_at,
        )


# ---- who may issue and reset ---------------------------------------------------------------------


@pytest.mark.parametrize("name", [LINK, RESET])
def test_an_admin_session_without_mfa_can_do_neither(world: World, name: str) -> None:
    client = World.client_for(world.a.users["admin"])  # made before the role needed MFA
    refused = _act(client, name, _membership_id(world.a, "buyer"))
    assert refused.status_code == 403 and refused.json()["code"] == "step_up_required"


@pytest.mark.parametrize("name", [LINK, RESET])
def test_only_an_admin_may_act_and_never_on_themselves(world: World, name: str) -> None:
    target = _membership_id(world.a, "viewer")
    for role in ("buyer", "approver", "viewer"):
        refused = _act(World.client_for(world.a.users[role]), name, target)
        assert refused.status_code == 403 and refused.json()["code"] == "permission_denied", role
    own = _act(_admin(world), name, _membership_id(world.a, "admin"))
    assert own.status_code == 403 and own.json()["code"] == "self_change_refused"
    assert _links(world.a.users["viewer"]) == [] and _links(world.a.users["admin"]) == []


@pytest.mark.parametrize("name", [LINK, RESET])
def test_a_member_of_another_tenant_answers_like_a_missing_one(world: World, name: str) -> None:
    victim = world.b.users["approver"]
    secret = enable_mfa(victim)
    foreign = _act(_admin(world), name, _membership_id(world.b, "approver"))
    missing = _act(_admin(world), name, 10**9)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json() and foreign.json()["code"] == "member_not_found"
    assert login_with_mfa(victim.email, PASSWORD, secret).status_code == 200
    assert _links(victim) == []


@pytest.mark.parametrize("name", [LINK, RESET])
def test_the_admin_must_give_their_password(world: World, name: str) -> None:
    target = _membership_id(world.a, "viewer")
    url = reverse(name, kwargs={"membership_id": target})
    assert _admin(world).post(url, {}, format="json").json()["code"] == "invalid_request"
    wrong = _act(_admin(world), name, target, "not-the-password-1")
    assert wrong.status_code == 400 and wrong.json()["code"] == "current_password_incorrect"
    (event,) = tenant_events(world.a.tenant, "mfa.admin_action_refused")
    assert event.payload == {"reason": "invalid_password"}
    assert event.actor_id == world.a.users["admin"].pk
    last = [_act(_admin(world), name, target, "not-the-password-1") for _ in range(5)][-1]
    assert last.status_code == 429
    assert _act(_admin(world), name, target).status_code == 429  # locked for the right one too


@pytest.mark.parametrize("name", [LINK, RESET])
def test_an_admin_with_mfa_needs_a_fresh_proof(world: World, name: str, clock: Any) -> None:
    admin = world.a.users["admin"]
    secret = enable_mfa(admin)
    client, _ = authed(admin.email, PASSWORD, secret)
    enable_mfa(world.a.users["viewer"])
    role = "viewer" if name == RESET else "buyer"
    clock.advance(6 * 60)
    stale = _act(client, name, _membership_id(world.a, role))
    assert stale.status_code == 403 and stale.json()["code"] == "step_up_required"
    assert mfa_post(client, "mfa-step-up", {"code": code_for(secret)}).status_code == 200
    assert _act(client, name, _membership_id(world.a, role)).status_code == 200


@pytest.mark.parametrize("name", [LINK, RESET])
def test_an_inactive_member_is_refused(world: World, name: str) -> None:
    inactive = world.inactive_member
    enable_mfa(inactive)
    with tenant_context(world.a.tenant):
        member_id = Membership.objects.get(user=inactive).pk
    response = _act(_admin(world), name, member_id)
    assert response.status_code == 409 and response.json()["code"] == "member_inactive"
    assert mfa.is_enabled(inactive)


def test_link_and_reset_each_refuse_the_other_ones_case(world: World) -> None:
    approver_id = _membership_id(world.a, "approver")
    nothing = _act(_admin(world), RESET, approver_id)
    assert nothing.status_code == 409 and nothing.json()["code"] == "mfa_not_enabled"
    enable_mfa(world.a.users["approver"])
    already = _act(_admin(world), LINK, approver_id)
    assert already.status_code == 409 and already.json()["code"] == "mfa_already_enabled"
    assert _links(world.a.users["approver"]) == []


# ---- administrator reset -------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["approver", "buyer"])
def test_reset_ends_everything_and_reenrolment_needs_the_link(
    world: World, role: str, clock: Any
) -> None:
    """Also for a buyer, whom policy does not require: the password alone must not be enough."""
    user = world.a.users[role]
    old_secret = enable_mfa(user)
    codes = mfa.regenerate_recovery_codes(user)
    session, response = authed(user.email, PASSWORD, old_secret)
    challenge = login(user.email).json()["challenge"]  # a login waiting for its second factor
    clock.advance(2)
    token = _token(_act(_admin(world), RESET, _membership_id(world.a, role)))

    assert not MfaCredential.objects.filter(user=user).exists()
    assert not MfaRecoveryCode.objects.filter(user=user).exists()
    assert session.get(reverse("accounts:me")).status_code == 401
    assert refresh(response.cookies["refresh_token"].value).status_code == 401
    assert verify(challenge, code_for(old_secret, 30)).status_code == 401
    assert verify(challenge, codes[0]).status_code == 401
    (event,) = tenant_events(world.a.tenant, "mfa.admin_reset")
    assert event.payload == {"reason": "requested"}
    assert event.actor_id == world.a.users["admin"].pk and event.target_id == str(user.pk)

    waiting = _challenge(user)  # the password alone does not sign in ...
    refused = mfa_post(waiting, "mfa-enroll-begin")  # ... and does not enrol
    assert refused.json()["code"] == "mfa_enrolment_link_required"
    secret = _begin(waiting, token).json()["secret"]
    done = mfa_post(waiting, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert done.status_code == 200
    user.refresh_from_db()
    assert user.mfa_reset_pending is False
    assert mfa.policy_for(user).required is (role == "approver")


def test_a_reset_user_reports_why_mfa_is_required(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    assert _act(_admin(world), RESET, _membership_id(world.a, "buyer")).status_code == 200
    buyer.refresh_from_db()
    assert mfa.policy_for(buyer) == mfa.Policy(True, "admin_reset")


def test_a_lost_link_after_a_reset_is_replaced_by_a_new_one(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    member_id = _membership_id(world.a, "buyer")
    lost = _token(_act(_admin(world), RESET, member_id))
    token = _token(_act(_admin(world), LINK, member_id))
    challenge = _challenge(buyer)
    assert _begin(challenge, lost).status_code == 400
    assert _begin(challenge, token).status_code == 200


def test_a_password_reset_does_not_lift_the_link_requirement(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    assert _act(_admin(world), RESET, _membership_id(world.a, "buyer")).status_code == 200
    buyer.refresh_from_db()
    body = {
        "uid": urlsafe_base64_encode(force_bytes(buyer.pk)),
        "token": default_token_generator.make_token(buyer),
        "new_password": NEW_PASSWORD,
    }
    assert mfa_post(APIClient(), "password-reset-confirm", body).status_code == 200
    stopped = login(buyer.email, NEW_PASSWORD).json()
    assert stopped["code"] == "mfa_enrollment_required"
    refused = mfa_post(bearer(stopped["challenge"]), "mfa-enroll-begin")
    assert refused.json()["code"] == "mfa_enrolment_link_required"


def test_a_pending_reset_holds_without_an_active_membership(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    _act(_admin(world), RESET, _membership_id(world.a, "buyer"))
    with tenant_context(world.a.tenant):
        services.remove_membership(
            actor=world.a.users["admin"], membership_id=_membership_id(world.a, "buyer")
        )
    buyer.refresh_from_db()
    assert mfa.policy_for(buyer) == mfa.Policy(True, "admin_reset")
    assert login(buyer.email).json()["code"] == "mfa_enrollment_required"


def test_enrolment_is_refused_without_an_active_membership(world: World) -> None:
    with pytest.raises(mfa.MfaAccountUnavailable):
        mfa.begin_enrolment(world.no_membership)


def test_a_password_change_in_flight_does_not_outlive_a_reset(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review F4: the reset lands after the view's checks and before its transaction."""
    buyer, admin = world.a.users["buyer"], world.a.users["admin"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    member_id = _membership_id(world.a, "buyer")
    real = views.password_problems

    def reset_now(password: str, user: User) -> list[dict[str, str]]:
        with tenant_context(world.a.tenant):
            services.reset_member_mfa(actor=admin, membership_id=member_id)
        return real(password, user)

    monkeypatch.setattr(views, "password_problems", reset_now)
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    response = mfa_post(client, "password-change", body)
    assert response.status_code == 401 and response.json()["code"] == "token_invalid"
    assert not RefreshTokenRecord.objects.filter(user=buyer, revoked_at__isnull=True).exists()
    assert User.objects.get(pk=buyer.pk).check_password(PASSWORD)


# ---- becoming an approver or administrator (review F1) -------------------------------------------


def _promote(world: World, role: str, new_role: str) -> None:
    with tenant_context(world.a.tenant):
        services.change_role(
            actor=world.a.users["admin"],
            membership_id=_membership_id(world.a, role),
            role=new_role,
        )


@pytest.mark.parametrize("new_role", ["approver", "admin"])
def test_a_promotion_removes_mfa_set_up_with_the_password_alone(
    world: World, new_role: str
) -> None:
    buyer = world.a.users["buyer"]
    client = World.client_for(buyer)
    secret = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)}).status_code == 200
    _promote(world, "buyer", new_role)
    assert not mfa.is_enabled(buyer)
    assert client.get(reverse("accounts:me")).status_code == 401
    (event,) = tenant_events(world.a.tenant, "mfa.admin_reset")
    assert event.payload == {"reason": "role_granted"}
    assert event.actor_id == world.a.users["admin"].pk
    refused = mfa_post(_challenge(buyer), "mfa-enroll-begin")
    assert refused.json()["code"] == "mfa_enrolment_link_required"


def test_a_promotion_keeps_the_sessions_of_a_member_with_trusted_mfa(world: World) -> None:
    buyer = world.a.users["buyer"]
    _enrol_with_link(buyer)
    client = World.client_for(buyer)
    _promote(world, "buyer", "approver")
    assert client.get(reverse("accounts:me")).json()["role"] == "approver"


def test_a_password_change_does_not_renew_a_session_that_now_needs_mfa(world: World) -> None:
    """Re-review R1."""
    buyer = world.a.users["buyer"]
    client = bearer(login(buyer.email).json()["access_token"])
    with tenant_context(world.a.tenant):
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    refused = mfa_post(client, "password-change", body)
    assert refused.status_code == 401 and refused.json()["code"] == "mfa_required_relogin"
    assert User.objects.get(pk=buyer.pk).check_password(PASSWORD)


def test_a_link_can_be_used_where_mfa_is_optional(world: World) -> None:
    """The sign-in does not stop, so the member passes the link while signed in."""
    buyer = world.a.users["buyer"]
    token = link_token(buyer)
    client = bearer(login(buyer.email).json()["access_token"])
    body = {"password": PASSWORD, "enrolment_link": token}
    secret = mfa_post(client, "mfa-enroll-begin", body).json()["secret"]
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)}).status_code == 200
    assert _payloads(world, "mfa.enroll_confirmed") == [{"codes_issued": 10, "with_link": True}]


def _enrol_with_link(user: User) -> None:
    client = World.client_for(user)
    body = {"password": PASSWORD, "enrolment_link": link_token(user)}
    secret = mfa_post(client, "mfa-enroll-begin", body).json()["secret"]
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)}).status_code == 200


def test_a_promotion_keeps_mfa_set_up_with_a_link(world: World) -> None:
    buyer = world.a.users["buyer"]
    _enrol_with_link(buyer)
    _promote(world, "buyer", "approver")
    assert mfa.is_enabled(buyer) and _payloads(world, "mfa.admin_reset") == []
    assert _payloads(world, "mfa.enroll_confirmed") == [{"codes_issued": 10, "with_link": True}]


def test_a_role_without_required_mfa_leaves_it_alone(world: World) -> None:
    viewer = world.a.users["viewer"]
    enable_mfa(viewer)
    _promote(world, "viewer", "buyer")
    assert mfa.is_enabled(viewer)


def test_another_tenants_link_does_not_vouch_for_a_new_approver(world: World) -> None:
    person = world.a.users["buyer"]
    _enrol_with_link(person)
    with tenant_context(world.a.tenant):
        services.remove_membership(
            actor=world.a.users["admin"], membership_id=_membership_id(world.a, "buyer")
        )
    with tenant_context(world.b.tenant):
        services.create_membership(actor=world.b.users["admin"], user=person, role="approver")
    assert not mfa.is_enabled(person)


def test_a_deactivated_account_with_self_made_mfa_is_not_promoted(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    User.objects.filter(pk=buyer.pk).update(is_active=False)
    with pytest.raises(MemberInactiveError):
        _promote(world, "buyer", "approver")
    with tenant_context(world.a.tenant):
        assert Membership.objects.get(user=buyer).role == "buyer"


def test_a_failed_audit_event_undoes_the_reset(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    approver = world.a.users["approver"]
    enable_mfa(approver)

    def broken(event_type: str, **_: Any) -> None:
        raise RuntimeError(event_type)

    monkeypatch.setattr(mfa, "emit", broken)
    with tenant_context(world.a.tenant), pytest.raises(RuntimeError, match="mfa.admin_reset"):
        services.reset_member_mfa(
            actor=world.a.users["admin"], membership_id=_membership_id(world.a, "approver")
        )
    approver.refresh_from_db()
    assert mfa.is_enabled(approver) and approver.mfa_reset_pending is False


# ---- replacing the authenticator -----------------------------------------------------------------


def _start_replacement(client: APIClient) -> str:
    begun = mfa_post(client, "mfa-replace-begin", {"password": PASSWORD})
    assert begun.status_code == 200, begun.json()
    assert begun["Cache-Control"] == "no-store" and begun.json()["expires_in"] == 900
    return str(begun.json()["secret"])


def test_an_approver_moves_to_a_new_authenticator(world: World, clock: Any) -> None:
    approver = world.a.users["approver"]
    old_secret = enable_mfa(approver)
    old_codes = mfa.regenerate_recovery_codes(approver)
    client, _ = authed(approver.email, PASSWORD, old_secret)
    clock.advance(30)
    other, other_login = authed(approver.email, PASSWORD, old_secret)
    new_secret = _start_replacement(client)
    # The old authenticator still works until the new one is confirmed.
    clock.advance(30)
    assert login_with_mfa(approver.email, PASSWORD, old_secret).status_code == 200
    done = mfa_post(client, "mfa-replace-confirm", {"code": code_for(new_secret)})
    assert done.status_code == 200, done.json()
    assert done.json()["status"] == "replaced" and done["Cache-Control"] == "no-store"
    new_codes = done.json()["recovery_codes"]
    assert len(new_codes) == 10 and set(new_codes).isdisjoint(old_codes)
    # This session stays, with a fresh proof; the others end.
    state = client.get(reverse("accounts:mfa-status")).json()
    assert state["enabled"] is True and state["step_up"]["fresh"] is True
    assert other.get(reverse("accounts:me")).status_code == 401
    ended = refresh(other_login.cookies["refresh_token"].value)
    assert ended.status_code == 401 and ended.json()["code"] == "token_revoked"
    clock.advance(60)
    challenge = login(approver.email).json()["challenge"]
    assert verify(challenge, code_for(old_secret)).status_code == 401
    assert verify(challenge, old_codes[0]).status_code == 401
    assert verify(challenge, code_for(new_secret)).status_code == 200
    assert _payloads(world, "mfa.replace_started") == [{}]
    assert _payloads(world, "mfa.replaced") == [{"codes_issued": 10}]


def test_a_recovery_code_login_can_replace_a_lost_phone(world: World) -> None:
    approver = world.a.users["approver"]
    enable_mfa(approver)
    codes = mfa.regenerate_recovery_codes(approver)
    signed_in = verify(login(approver.email).json()["challenge"], codes[0])
    client = bearer(signed_in.json()["access_token"])
    secret = _start_replacement(client)
    assert mfa_post(client, "mfa-replace-confirm", {"code": code_for(secret)}).status_code == 200


def test_replace_needs_a_fresh_proof_and_the_password(world: World, clock: Any) -> None:
    approver = world.a.users["approver"]
    secret = enable_mfa(approver)
    client, _ = authed(approver.email, PASSWORD, secret)
    assert mfa_post(client, "mfa-replace-begin").json()["code"] == "invalid_request"
    wrong = mfa_post(client, "mfa-replace-begin", {"password": "not-the-password-1"})
    assert wrong.status_code == 400 and wrong.json()["code"] == "current_password_incorrect"
    assert _payloads(world, "mfa.replace_failed") == [{"reason": "invalid_password"}]
    clock.advance(6 * 60)
    stale = mfa_post(client, "mfa-replace-begin", {"password": PASSWORD})
    assert stale.status_code == 403 and stale.json()["code"] == "step_up_required"
    assert MfaCredential.objects.get(user=approver).replacement_started_at is None


def test_a_user_without_mfa_cannot_replace(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    begin = mfa_post(client, "mfa-replace-begin", {"password": PASSWORD})
    assert begin.json()["code"] == "step_up_required"
    confirm = mfa_post(client, "mfa-replace-confirm", {"code": "123456"})
    assert confirm.status_code == 409 and confirm.json()["code"] == "mfa_not_enabled"


def test_a_wrong_code_or_the_old_authenticator_does_not_confirm(world: World, clock: Any) -> None:
    approver = world.a.users["approver"]
    old_secret = enable_mfa(approver)
    client, _ = authed(approver.email, PASSWORD, old_secret)
    _start_replacement(client)
    clock.advance(30)
    refused = mfa_post(client, "mfa-replace-confirm", {"code": code_for(old_secret)})
    assert refused.status_code == 400 and refused.json()["code"] == "invalid_mfa_code"
    assert _payloads(world, "mfa.replace_failed") == [{"reason": "invalid_code"}]
    last = [mfa_post(client, "mfa-replace-confirm", {"code": "000000"}) for _ in range(5)][-1]
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert _payloads(world, "mfa.replaced") == []


def test_an_unconfirmed_replacement_expires_and_a_restart_discards_it(
    world: World, clock: Any
) -> None:
    approver = world.a.users["approver"]
    old_secret = enable_mfa(approver)
    client, _ = authed(approver.email, PASSWORD, old_secret)
    none = mfa_post(client, "mfa-replace-confirm", {"code": "123456"})
    assert none.status_code == 409 and none.json()["code"] == "mfa_no_pending_replacement"
    first = _start_replacement(client)
    second = _start_replacement(client)
    assert mfa_post(client, "mfa-replace-confirm", {"code": code_for(first)}).status_code == 400
    clock.advance(16 * 60)
    # The access token has expired as well; sign in again to look at the replacement itself.
    client, _ = authed(approver.email, PASSWORD, old_secret)
    late = mfa_post(client, "mfa-replace-confirm", {"code": code_for(second)})
    assert late.status_code == 409 and late.json()["code"] == "mfa_no_pending_replacement"


def test_key_rotation_moves_a_waiting_replacement_too(world: World, settings: Any) -> None:
    approver = world.a.users["approver"]
    old_secret = enable_mfa(approver)
    client, _ = authed(approver.email, PASSWORD, old_secret)
    new_secret = _start_replacement(client)
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {"m1": settings.MFA_ENCRYPTION_KEY}
    settings.MFA_ENCRYPTION_KEY = Fernet.generate_key().decode()
    settings.MFA_ENCRYPTION_KEY_ID = "m2"
    assert mfa.reencrypt_all(dry_run=True) == 2
    assert mfa.reencrypt_all() == 2 and mfa.reencrypt_all() == 0
    row = MfaCredential.objects.get(user=approver)
    assert (row.key_id, row.replacement_key_id) == ("m2", "m2")
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {}
    done = mfa_post(client, "mfa-replace-confirm", {"code": code_for(new_secret)})
    assert done.status_code == 200


def test_rotation_finds_a_replacement_left_on_the_old_key(world: World, settings: Any) -> None:
    """The active secret is on the new key already; only the waiting one still needs the old."""
    approver = world.a.users["approver"]
    old_secret = enable_mfa(approver)
    client, _ = authed(approver.email, PASSWORD, old_secret)
    _start_replacement(client)
    MfaCredential.objects.filter(user=approver).update(replacement_key_id="m0")
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {"m0": settings.MFA_ENCRYPTION_KEY}
    assert mfa.reencrypt_all() == 1
    assert MfaCredential.objects.get(user=approver).replacement_key_id == "m1"


# ---- the operator command ------------------------------------------------------------------------


def _command(*args: str) -> str:
    out = io.StringIO()
    call_command("mfa_enrolment_link", *args, stdout=out)
    return out.getvalue()


def test_the_operator_command_rescues_a_sole_administrator(world: World) -> None:
    admin = world.a.users["admin"]
    enable_mfa(admin)
    args = ("--tenant", "a", "--email", admin.email)
    with pytest.raises(CommandError, match="mfa_already_enabled"):
        _command(*args)
    assert mfa.is_enabled(admin)
    printed = _command(*args, "--reset")
    token = printed.split("#token=")[1].split()[0]
    (event,) = tenant_events(world.a.tenant, "mfa.admin_reset")
    assert event.actor_id is None and event.target_id == str(admin.pk)
    challenge = _challenge(admin)
    secret = _begin(challenge, token).json()["secret"]
    done = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert done.status_code == 200


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (("--tenant", "nope", "--email", "admin-a@example.com"), "tenant_not_found"),
        (("--tenant", "c", "--email", "admin-c@example.com"), "tenant_inactive"),
        (("--tenant", "a", "--email", "ghost@example.com"), "user_not_found"),
        (("--tenant", "a", "--email", "admin-b@example.com"), "not_a_member"),
        (("--tenant", "a", "--email", "inactive-member@example.com"), "member_inactive"),
        (("--tenant", "a", "--email", "admin-a@example.com", "--reset"), "mfa_not_enabled"),
    ],
)
def test_the_operator_command_refuses_and_writes_nothing(
    world: World, args: tuple[str, ...], code: str
) -> None:
    with pytest.raises(CommandError, match=code):
        _command(*args)
    for side in (world.a, world.b):
        with tenant_context(side.tenant):
            assert not MfaEnrolmentLink.objects.exists()


# ---- nothing leaks -------------------------------------------------------------------------------


def test_no_link_or_secret_reaches_the_audit_log_or_the_application_log(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    approver = world.a.users["approver"]
    enable_mfa(approver)
    token = _token(_act(_admin(world), RESET, _membership_id(world.a, "approver")))
    challenge = _challenge(approver)
    secret = _begin(challenge, token).json()["secret"]
    done = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)}).json()
    replacement = _start_replacement(bearer(done["access_token"]))
    with tenant_context(world.a.tenant):
        rows = [str(vars(e)) for e in AuditEvent.objects.all()]
    text = "\n".join([*rows, caplog.text])
    for value in (token, secret, replacement, *done["recovery_codes"]):
        assert value not in text
    assert platform_events("mfa.admin_reset") == []
    link = enrolment_links.IssuedLink("https://x/#token=abc", approver.date_joined)
    assert "abc" not in repr(link) and "abc" not in repr(mfa.Enrolment("abc", "abc"))
