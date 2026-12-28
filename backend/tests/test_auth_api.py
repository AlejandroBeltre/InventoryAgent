"""S2-01: login, token refresh, logout, me, password change and reset (JWT)."""

from __future__ import annotations

import base64
import json
import math
from datetime import timedelta
from typing import Any

import pytest
from accounts import login_failures, tokens
from accounts._write_guard import service_writes
from accounts.models import AuthThrottle, Membership, RefreshTokenRecord, User
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from tenants.context import tenant_context

from tests.auth_helpers import (
    bearer,
    login,
    platform_events,
    post,
    refresh,
    refresh_cookie,
    tenant_events,
)
from tests.conftest import Clock
from tests.harness.world import PASSWORD, World

pytestmark = pytest.mark.django_db

BUYER_A = "buyer-a@example.com"
NOBODY = "nobody@example.com"  # exists, no membership
UNKNOWN = "ghost@example.com"  # does not exist
NEW_PASSWORD = "Tr0ub4dor&3-horse-staple"  # noqa: S105 - test value


def claims_of(token: str) -> dict[str, Any]:
    body = token.split(".")[1]
    decoded: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return decoded


def me(access: str, **extra: Any) -> Any:
    return bearer(access).get(reverse("accounts:me"), **extra)


# ---- login ------------------------------------------------------------------------


def test_login_success_returns_access_token_and_refresh_cookie(world: World) -> None:
    response = login(BUYER_A)
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "Bearer"  # noqa: S105 and body["expires_in"] <= 600
    assert body["user"]["email"] == BUYER_A
    assert body["user"]["role"] == "buyer" and body["user"]["tenant"]["slug"] == "a"
    assert body["user"]["state"] == "active"
    assert response["Cache-Control"] == "no-store"
    assert refresh_cookie(response) not in json.dumps(body)  # refresh token only in the cookie
    assert me(body["access_token"]).status_code == 200


def test_refresh_cookie_flags_and_scope(world: World) -> None:
    morsel = login(BUYER_A).cookies["refresh_token"]
    assert morsel["httponly"] is True
    assert morsel["samesite"] == "Strict"
    assert morsel["path"] == "/api/auth/token/"
    assert 0 < int(morsel["max-age"]) <= 8 * 3600


def test_cookie_is_secure_in_production_settings(settings: Any, world: World) -> None:
    settings.AUTH_REFRESH_COOKIE_SECURE = True
    assert login(BUYER_A).cookies["refresh_token"]["secure"] is True


def test_tokens_carry_only_the_fixed_claims_and_no_tenant_role_or_permission(
    world: World,
) -> None:
    response = login(BUYER_A)
    access, refresh_token = response.json()["access_token"], refresh_cookie(response)
    for token in (access, refresh_token):
        c = claims_of(token)
        assert set(c) == {"sub", "jti", "iat", "exp", "type", "iss", "aud"}
        assert c["sub"] == str(world.a.users["buyer"].pk)
        values = json.dumps([c["sub"], c["jti"], c["type"], c["iss"], c["aud"]]).lower()
        for word in ("tenant", "role", "buyer", "permission", "@"):
            assert word not in values
    assert claims_of(access)["type"] == "access"
    assert claims_of(refresh_token)["type"] == "refresh"
    assert claims_of(access)["jti"] == claims_of(refresh_token)["jti"]


def test_login_writes_a_tenant_audit_event_for_a_member(world: World) -> None:
    login(BUYER_A)
    events = tenant_events(world.a.tenant, "auth.login_succeeded")
    assert len(events) == 1
    assert events[0].actor_id == world.a.users["buyer"].pk
    assert events[0].payload == {}
    assert platform_events("auth.login_succeeded") == []


def test_login_of_a_tenantless_user_is_a_platform_event(world: World) -> None:
    response = login(NOBODY)
    assert response.status_code == 200
    assert response.json()["user"]["state"] == "no_active_tenant"
    assert response.json()["user"]["tenant"] is None
    assert len(platform_events("auth.login_succeeded")) == 1


def test_email_is_normalised_on_login(world: World) -> None:
    assert login("  BUYER-A@Example.COM ").status_code == 200
    assert login("ｂｕｙｅｒ-a@example.com").status_code == 200  # fullwidth letters, NFKC


def test_login_updates_last_login(world: World) -> None:
    user = world.a.users["buyer"]
    assert user.last_login is None
    login(BUYER_A)
    user.refresh_from_db()
    assert user.last_login is not None


@pytest.mark.parametrize("email", ["", "no-at-sign", "a@b", "x@y@z.com", "a b@c.com", "é@x.com"])
def test_malformed_email_is_a_400_with_codes(email: str, world: World) -> None:
    response = login(email)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "invalid_request"
    assert body["errors"]["email"][0]["code"] in {"invalid", "blank"}


def test_missing_and_oversized_password_are_400(world: World) -> None:
    assert post(APIClient(), "login", {"email": BUYER_A}).status_code == 400
    assert login(BUYER_A, "x" * 2000).status_code == 400
    assert post(APIClient(), "login", {"email": BUYER_A, "password": ""}).status_code == 400


def test_wrong_password_is_401_with_a_code(world: World) -> None:
    response = login(BUYER_A, "wrong")
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_credentials"
    assert "access_token" not in response.json() and not response.cookies


def test_known_and_unknown_email_get_identical_responses(world: World) -> None:
    known = login(BUYER_A, "wrong")
    unknown = login(UNKNOWN, "wrong")
    assert known.status_code == unknown.status_code == 401
    assert known.json() == unknown.json()
    assert sorted(k for k, _ in known.items()) == sorted(k for k, _ in unknown.items())
    User.objects.create_user("inactive@example.com", PASSWORD, is_active=False)
    gone = login("inactive@example.com", PASSWORD)  # right password, inactive account
    assert gone.status_code == 401 and gone.json() == known.json()


def test_unknown_email_still_pays_the_hashing_cost(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timing class: the unknown-user path hashes a password, like the known-user path."""
    from django.contrib.auth.hashers import MD5PasswordHasher

    calls: list[str] = []
    original = MD5PasswordHasher.encode

    def counting(self: Any, password: str, salt: str, *a: Any, **k: Any) -> str:
        calls.append(password)
        return original(self, password, salt, *a, **k)

    monkeypatch.setattr(MD5PasswordHasher, "encode", counting)
    login(UNKNOWN, "wrong-1")
    unknown_calls = len(calls)
    calls.clear()
    login(BUYER_A, "wrong-2")
    assert unknown_calls == len(calls) >= 1  # the same number of hash computations


# ---- lockout and rate limits ----------------------------------------------------------


def _fail(email: str, n: int, **extra: Any) -> list[Any]:
    return [login(email, "wrong", **extra) for _ in range(n)]


def test_lockout_after_five_failures_with_an_explicit_code(world: World) -> None:
    results = _fail(BUYER_A, 5)
    assert [r.status_code for r in results[:4]] == [401] * 4
    last = results[4]
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert last.json()["retry_after"] == 900 and last["Retry-After"] == "900"
    right = login(BUYER_A)  # even the right password is refused while locked
    assert right.status_code == 429 and right.json()["code"] == "account_locked"
    assert "access_token" not in right.json()


def test_lock_expires_after_the_cool_down(world: World, clock: Clock) -> None:
    _fail(BUYER_A, 5)
    assert login(BUYER_A).status_code == 429
    clock.advance(899)
    assert login(BUYER_A).status_code == 429
    clock.advance(2)
    assert login(BUYER_A).status_code == 200


def test_success_resets_the_failure_count(world: World) -> None:
    _fail(BUYER_A, 4)
    assert login(BUYER_A).status_code == 200
    assert [r.status_code for r in _fail(BUYER_A, 4)] == [401] * 4


def test_lockout_of_an_unknown_email_looks_exactly_the_same(world: World) -> None:
    known = [r.json() for r in _fail(BUYER_A, 7)]
    unknown = [r.json() for r in _fail(UNKNOWN, 7)]
    assert known == unknown
    assert unknown[4]["code"] == "account_locked"


def test_lockout_does_not_spill_onto_other_accounts_of_the_same_ip(world: World) -> None:
    _fail(BUYER_A, 5, REMOTE_ADDR="10.0.0.1")
    other = login(world.b.users["buyer"].email, REMOTE_ADDR="10.0.0.1")
    assert other.status_code == 200
    # S2-27: the lock is per account AND network; the same account elsewhere is not locked
    # (tests/test_lockout_policy.py covers the pair, the ceiling and the reset).
    assert login(BUYER_A, REMOTE_ADDR="10.0.0.2").status_code == 200


def test_per_ip_rate_limit(world: World) -> None:
    for i in range(20):
        assert login(f"user{i}@example.com", "x", REMOTE_ADDR="10.9.9.9").status_code == 401
    blocked = login(BUYER_A, REMOTE_ADDR="10.9.9.9")
    assert blocked.status_code == 429 and blocked.json()["code"] == "rate_limited"
    assert blocked["Retry-After"]
    assert login(BUYER_A, REMOTE_ADDR="10.9.9.8").status_code == 200  # another address


def test_forwarded_header_is_ignored_unless_proxies_are_configured(
    world: World, settings: Any
) -> None:
    for i in range(20):
        login(f"u{i}@example.com", "x", HTTP_X_FORWARDED_FOR=f"1.1.1.{i}")
    assert login(BUYER_A, HTTP_X_FORWARDED_FOR="9.9.9.9").status_code == 429  # same REMOTE_ADDR
    settings.AUTH_TRUSTED_PROXY_COUNT = 1
    spoof = login(BUYER_A, HTTP_X_FORWARDED_FOR="6.6.6.6, 7.7.7.7")  # rightmost entry counts
    assert spoof.status_code == 200


def test_counters_store_only_hashes(world: World) -> None:
    login(UNKNOWN, "wrong", REMOTE_ADDR="203.0.113.7")
    dump = " ".join(f"{r.scope} {r.key_hash}" for r in AuthThrottle.objects.all())
    assert "ghost" not in dump and "203.0.113.7" not in dump and "example.com" not in dump


def test_old_throttle_rows_are_purged(world: World, clock: Clock) -> None:
    login(UNKNOWN, "wrong")
    assert AuthThrottle.objects.count() == 3  # the IP, account-and-IP and account keys
    clock.advance(25 * 3600)
    login("another@example.com", "wrong")  # creating a row purges stale ones
    assert AuthThrottle.objects.count() == 3


# ---- audit of failures ------------------------------------------------------------------
# S2-27: failed logins are summarised per window (accounts.login_failures), so these tests
# close the window and run the sweep before reading the log.


def _summarise(clock: Clock) -> None:
    clock.advance(901)
    login_failures.flush_all()


def test_failed_login_of_an_unknown_email_stores_nothing_identifying(
    world: World, clock: Clock
) -> None:
    login(UNKNOWN, "wrong-password-1")
    _summarise(clock)
    events = platform_events("auth.login_failed")
    assert len(events) == 1
    event = events[0]
    assert event.payload["reason"] == "invalid_credentials" and event.payload["count"] == 1
    assert event.actor_id is None and event.target_id == ""
    blob = json.dumps(
        [event.payload, event.target_model, event.target_id, event.correlation_id]
    ).lower()
    assert "ghost" not in blob and "example" not in blob and "wrong-password" not in blob


def test_failed_login_of_a_member_is_a_tenant_event(world: World, clock: Clock) -> None:
    login(BUYER_A, "wrong")
    _summarise(clock)
    events = tenant_events(world.a.tenant, "auth.login_failed")
    assert len(events) == 1 and events[0].payload["reason"] == "invalid_credentials"
    assert events[0].target_id == str(world.a.users["buyer"].pk) and events[0].actor_id is None
    assert tenant_events(world.b.tenant, "auth.login_failed") == []


def test_failed_login_of_a_tenantless_user_is_a_platform_event(world: World, clock: Clock) -> None:
    login(NOBODY, "wrong")
    _summarise(clock)
    events = platform_events("auth.login_failed")
    assert len(events) == 1 and events[0].target_id == str(world.no_membership.pk)


def test_lockout_is_audited_once(world: World) -> None:
    _fail(BUYER_A, 5)
    login(BUYER_A, "wrong")  # refused while locked: no new lock event
    login(BUYER_A)
    events = tenant_events(world.a.tenant, "auth.account_locked")
    assert len(events) == 1
    assert events[0].payload == {"lockout_seconds": 900, "scope": "account_ip"}


def test_inactive_account_failure_names_the_reason_only_in_the_audit_log(
    world: World, clock: Clock
) -> None:
    User.objects.create_user("inactive@example.com", PASSWORD, is_active=False)
    response = login("inactive@example.com")
    assert response.json()["code"] == "invalid_credentials"
    _summarise(clock)
    assert [e.payload["reason"] for e in platform_events("auth.login_failed")] == ["user_inactive"]


def test_no_audit_payload_anywhere_contains_a_secret(world: World, clock: Clock) -> None:
    login(BUYER_A, "S3cret-Wrong-Pw")
    login(BUYER_A)
    login(UNKNOWN, "S3cret-Wrong-Pw")
    _summarise(clock)
    everything = json.dumps(
        [e.payload for e in tenant_events(world.a.tenant, "auth.login_failed")]
        + [e.payload for e in platform_events("auth.login_failed")]
    )
    assert "S3cret" not in everything and PASSWORD not in everything


def test_atomic_requests_is_off_so_failure_events_survive(settings: Any) -> None:
    """A failed login has nothing to roll back: its event is committed by its own atomic
    block and the view then RETURNS. ATOMIC_REQUESTS would wrap the whole request; keep it off."""
    for config in settings.DATABASES.values():
        assert not config.get("ATOMIC_REQUESTS", False)


def test_event_failure_rolls_back_the_issued_tokens(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import accounts.views as views

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(views, "emit", boom)
    client = APIClient(raise_request_exception=False)
    response = client.post(
        reverse("accounts:login"), {"email": BUYER_A, "password": PASSWORD}, format="json"
    )
    assert response.status_code == 500
    assert not RefreshTokenRecord.objects.exists()  # no token was delivered or kept
    assert "refresh_token" not in response.cookies


# ---- MFA extension point -----------------------------------------------------------------


def mfa_hook(request: Any, user: User) -> None:
    from accounts.errors import AuthApiError

    raise AuthApiError("mfa_required", "MFA required", status_code=403)


def test_post_password_hook_can_stop_a_login_before_any_token_exists(
    world: World, settings: Any
) -> None:
    settings.AUTH_POST_PASSWORD_HOOKS = ["tests.test_auth_api.mfa_hook"]
    response = login(BUYER_A)
    assert response.status_code == 403 and response.json()["code"] == "mfa_required"
    assert not RefreshTokenRecord.objects.exists()
    assert login(BUYER_A, "wrong").status_code == 401  # a wrong password never reaches the hook


# ---- refresh -----------------------------------------------------------------------------


def test_refresh_rotates_and_returns_a_new_pair(world: World) -> None:
    first = login(BUYER_A)
    second = refresh(refresh_cookie(first))
    assert second.status_code == 200
    assert second.json()["access_token"] != first.json()["access_token"]
    assert second.cookies["refresh_token"].value != refresh_cookie(first)
    assert second.cookies["refresh_token"]["httponly"] is True
    assert me(second.json()["access_token"]).status_code == 200
    assert (
        len({r.family_id for r in RefreshTokenRecord.objects.all()}) == 1
    )  # one login, one family


def test_refresh_limit_leaves_room_for_an_office_and_then_says_when_to_retry(
    world: World, settings: Any, clock: Clock
) -> None:
    """S2-42: 30 people behind one address, three tabs each: every tab renews its access token
    when it expires, and each person also reloads ten times in the window."""
    window = settings.AUTH_THROTTLES["refresh_ip"]["window"]
    renewals_per_tab = math.ceil(window / settings.JWT_ACCESS_SECONDS)
    normal_use = 30 * (3 * renewals_per_tab + 10)
    limit = settings.AUTH_THROTTLES["refresh_ip"]["limit"]
    assert normal_use <= limit

    cookie = refresh_cookie(refresh(refresh_cookie(login(BUYER_A))))  # one refresh used
    row = AuthThrottle.objects.get(scope="refresh_ip")
    AuthThrottle.objects.filter(pk=row.pk).update(count=limit - 1)
    last = refresh(cookie)
    assert last.status_code == 200
    clock.advance(60)
    blocked = refresh(refresh_cookie(last))
    assert blocked.status_code == 429 and blocked.json()["code"] == "rate_limited"
    assert blocked.json()["retry_after"] == window - 60
    assert blocked["Retry-After"] == str(window - 60)
    other = refresh("garbage", REMOTE_ADDR="10.0.0.2")
    assert other.json()["code"] == "token_invalid"  # another network is not held back
    clock.advance(window - 59)
    assert refresh(refresh_cookie(last)).status_code == 200  # the refusal kept the session


def test_refresh_needs_the_custom_header(world: World) -> None:
    cookie = refresh_cookie(login(BUYER_A))
    client = APIClient()
    client.cookies["refresh_token"] = cookie
    response = client.post(reverse("accounts:token-refresh"))
    assert response.status_code == 403 and response.json()["code"] == "refresh_request_forbidden"
    wrong = client.post(reverse("accounts:token-refresh"), HTTP_X_AUTH_REFRESH="0")
    assert wrong.status_code == 403
    assert refresh(cookie).status_code == 200  # nothing was consumed by the refusals


def test_refresh_refuses_a_foreign_origin(world: World) -> None:
    cookie = refresh_cookie(login(BUYER_A))
    assert refresh(cookie, HTTP_ORIGIN="https://evil.example").status_code == 403
    assert refresh(cookie, HTTP_ORIGIN="http://localhost:5173").status_code == 200


def test_refresh_without_cookie_is_401_with_a_code(world: World) -> None:
    response = APIClient().post(reverse("accounts:token-refresh"), HTTP_X_AUTH_REFRESH="1")
    assert response.status_code == 401 and response.json()["code"] == "refresh_token_missing"


def test_refresh_with_a_garbage_or_access_token_is_invalid(world: World) -> None:
    assert refresh("garbage").json()["code"] == "token_invalid"
    access = login(BUYER_A).json()["access_token"]
    assert refresh(access).json()["code"] == "token_invalid"  # wrong token type


def test_refresh_token_is_not_accepted_as_a_bearer_token(world: World) -> None:
    response = me(refresh_cookie(login(BUYER_A)))
    assert response.status_code == 401 and response.json()["code"] == "token_invalid"


def test_reuse_of_a_rotated_refresh_token_revokes_the_family(world: World) -> None:
    first = login(BUYER_A)
    old_refresh = refresh_cookie(first)
    second = refresh(old_refresh)
    assert second.status_code == 200
    replay = refresh(old_refresh)  # the attacker (or a bug) replays the rotated token
    assert replay.status_code == 401 and replay.json()["code"] == "token_reuse_detected"
    assert replay.cookies["refresh_token"]["max-age"] == 0  # cookie cleared
    # The whole family is dead: the newest refresh token and both access tokens.
    assert refresh(refresh_cookie(second)).status_code == 401
    assert me(second.json()["access_token"]).status_code == 401
    assert me(first.json()["access_token"]).status_code == 401
    assert not RefreshTokenRecord.objects.filter(revoked_at__isnull=True).exists()
    events = tenant_events(world.a.tenant, "auth.refresh_reuse_detected")
    assert len(events) == 1 and events[0].payload == {}


def test_reuse_only_revokes_that_family(world: World) -> None:
    mine = login(BUYER_A)
    other_device = login(BUYER_A)
    old = refresh_cookie(mine)
    refresh(old)
    assert refresh(old).json()["code"] == "token_reuse_detected"
    assert refresh(refresh_cookie(other_device)).status_code == 200


def test_refresh_token_expires(world: World, clock: Clock) -> None:
    cookie = refresh_cookie(login(BUYER_A))
    clock.advance(8 * 3600 + 10)
    response = refresh(cookie)
    assert response.status_code == 401 and response.json()["code"] == "token_expired"


def test_access_token_expires_after_ten_minutes(world: World, clock: Clock) -> None:
    # Token times are whole seconds. Start at a new one, or the rounding can use up the last second.
    clock.advance(1 - timezone.now().timestamp() % 1)
    access = login(BUYER_A).json()["access_token"]
    clock.advance(600 + 4)
    assert me(access).status_code == 200  # inside the 5 second leeway
    clock.advance(10)
    response = me(access)
    assert response.status_code == 401 and response.json()["code"] == "token_expired"
    assert response["WWW-Authenticate"].startswith("Bearer")


def test_refresh_chain_has_an_absolute_lifetime(world: World, clock: Clock) -> None:
    response = login(BUYER_A)
    for _ in range(30):  # 30 x 7 hours > 7 days: rotation cannot extend a login forever
        clock.advance(7 * 3600)
        response = refresh(refresh_cookie(response))
        if response.status_code != 200:
            break
    assert response.status_code == 401 and response.json()["code"] == "token_expired"


def test_refresh_is_not_audited_per_rotation(world: World) -> None:
    refresh(refresh_cookie(login(BUYER_A)))
    assert len(tenant_events(world.a.tenant, "auth.login_succeeded")) == 1


def test_refresh_for_a_deactivated_user_fails(world: World) -> None:
    cookie = refresh_cookie(login(BUYER_A))
    User.objects.filter(pk=world.a.users["buyer"].pk).update(is_active=False)
    assert refresh(cookie).json()["code"] == "token_invalid"


# ---- logout -------------------------------------------------------------------------------


def test_logout_revokes_this_login_only(world: World) -> None:
    mine = login(BUYER_A)
    other = login(BUYER_A)
    response = bearer(mine.json()["access_token"]).post(reverse("accounts:logout"))
    assert response.status_code == 200 and response.json() == {"status": "logged_out"}
    assert response.cookies["refresh_token"]["max-age"] == 0
    assert refresh(refresh_cookie(mine)).status_code == 401
    assert me(mine.json()["access_token"]).status_code == 401
    assert refresh(refresh_cookie(other)).status_code == 200  # other device unaffected
    events = tenant_events(world.a.tenant, "auth.logout")
    assert [e.payload for e in events] == [{"all_devices": False}]


def test_logout_everywhere_cuts_off_every_token(world: World) -> None:
    one, two = login(BUYER_A), login(BUYER_A)
    response = bearer(one.json()["access_token"]).post(
        reverse("accounts:logout"), {"all_devices": True}, format="json"
    )
    assert response.status_code == 200
    for r in (one, two):
        assert me(r.json()["access_token"]).status_code == 401
        assert refresh(refresh_cookie(r)).status_code == 401
    after = login(BUYER_A)  # a new login works and is not cut off by the old cut-off time
    assert me(after.json()["access_token"]).status_code == 200


def test_logout_requires_authentication(world: World) -> None:
    response = APIClient().post(reverse("accounts:logout"))
    assert response.status_code == 401 and response.json()["code"] == "not_authenticated"


def test_tenantless_user_can_log_out(world: World) -> None:
    access = login(NOBODY).json()["access_token"]
    assert bearer(access).post(reverse("accounts:logout")).status_code == 200
    assert len(platform_events("auth.logout")) == 1


# ---- me -----------------------------------------------------------------------------------


def test_me_reports_tenant_role_and_locale(world: World) -> None:
    User.objects.filter(pk=world.a.users["buyer"].pk).update(locale="es")
    body = me(login("buyer-a@example.com").json()["access_token"]).json()
    assert body["role"] == "buyer" and body["locale"] == "es"
    assert body["tenant"] == {
        "id": world.a.tenant.pk,
        "name": world.a.tenant.name,
        "slug": "a",
        "currency_code": None,
    }
    assert body["state"] == "active" and body["denial_reason"] is None


def test_me_for_a_tenantless_user_has_an_explicit_state(world: World) -> None:
    response = me(login(NOBODY).json()["access_token"])
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "no_active_tenant" and body["denial_reason"] == "no_membership"
    assert body["tenant"] is None and body["role"] is None


def test_me_honours_no_tenant_selector(world: World) -> None:
    access = login(BUYER_A).json()["access_token"]
    victim = world.b.tenant.pk
    for params in ({"tenant": victim}, {"tenant_id": victim}):
        assert bearer(access).get(reverse("accounts:me"), params).json()["tenant"]["slug"] == "a"
    other = me(access, HTTP_X_TENANT=str(victim))
    assert other.json()["tenant"]["slug"] == "a"


def test_me_requires_a_token(world: World) -> None:
    assert APIClient().get(reverse("accounts:me")).status_code == 401


# ---- the database decides, on every request (tokens carry no authority) -----------------------


def test_demoted_role_takes_effect_immediately(world: World, settings: Any) -> None:
    access = login(BUYER_A).json()["access_token"]
    settings.ROOT_URLCONF = "tests.testapp.api_urls"
    client = bearer(access)
    assert client.post("/widgets/", {"name": "w"}, format="json").status_code == 201
    with tenant_context(world.a.tenant), service_writes():
        Membership.objects.filter(user_id=world.a.users["buyer"].pk).update(role="viewer")
    assert client.post("/widgets/", {"name": "w2"}, format="json").status_code == 403
    assert client.get("/widgets/").status_code == 200  # a viewer still reads
    settings.ROOT_URLCONF = "config.urls"
    assert me(access).json()["role"] == "viewer"


@pytest.mark.parametrize("what", ["membership", "tenant", "user"])
def test_deactivation_takes_effect_immediately(world: World, settings: Any, what: str) -> None:
    access = login(BUYER_A).json()["access_token"]
    settings.ROOT_URLCONF = "tests.testapp.api_urls"
    assert bearer(access).get("/widgets/").status_code == 200
    user = world.a.users["buyer"]
    if what == "membership":
        with tenant_context(world.a.tenant), service_writes():
            Membership.objects.filter(user_id=user.pk).update(is_active=False)
    elif what == "tenant":
        world.a.tenant.is_active = False
        world.a.tenant.save(update_fields=["is_active"])
    else:
        User.objects.filter(pk=user.pk).update(is_active=False)
    response = bearer(access).get("/widgets/")
    assert response.status_code in (401, 403)
    settings.ROOT_URLCONF = "config.urls"
    if what != "user":
        assert response.json()["code"] in {"no_active_tenant", "permission_denied"}
        body = me(access).json()
        assert body["state"] == "no_active_tenant"
        assert body["denial_reason"] == f"{what}_inactive"
    else:
        assert me(access).status_code == 401


# ---- password change -----------------------------------------------------------------------


def change(access: str, current: str, new: str) -> Any:
    return post(
        bearer(access), "password-change", {"current_password": current, "new_password": new}
    )


def test_password_change_revokes_everything_and_returns_fresh_tokens(world: World) -> None:
    mine, other = login(BUYER_A), login(BUYER_A)
    response = change(mine.json()["access_token"], PASSWORD, NEW_PASSWORD)
    assert response.status_code == 200 and response.json()["access_token"]
    assert me(mine.json()["access_token"]).status_code == 401  # old access dead
    assert me(other.json()["access_token"]).status_code == 401  # other device too
    assert refresh(refresh_cookie(mine)).status_code == 401
    assert refresh(refresh_cookie(other)).status_code == 401
    assert me(response.json()["access_token"]).status_code == 200  # the new pair works
    assert refresh(refresh_cookie(response)).status_code == 200
    assert login(BUYER_A, PASSWORD).status_code == 401
    assert login(BUYER_A, NEW_PASSWORD).status_code == 200


def test_cutoff_time_alone_rejects_older_tokens(world: World) -> None:
    """Even a token whose record was NOT revoked is refused: the cut-off is a separate control."""
    response = login(BUYER_A)
    User.objects.filter(pk=world.a.users["buyer"].pk).update(
        token_valid_after=tokens._now() + timedelta(seconds=2)
    )
    assert me(response.json()["access_token"]).status_code == 401
    assert refresh(refresh_cookie(response)).json()["code"] == "token_invalid"


def test_password_change_audit_event_is_a_platform_event_without_secrets(world: World) -> None:
    access = login(BUYER_A).json()["access_token"]
    change(access, PASSWORD, NEW_PASSWORD)
    events = platform_events("auth.password_changed")
    assert len(events) == 1 and events[0].payload == {}
    assert events[0].actor_id == world.a.users["buyer"].pk
    assert events[0].target_id == str(world.a.users["buyer"].pk)
    assert tenant_events(world.a.tenant, "auth.password_changed") == []


def test_password_change_wrong_current_password(world: World) -> None:
    access = login(BUYER_A).json()["access_token"]
    response = change(access, "nope", NEW_PASSWORD)
    assert response.status_code == 400
    assert response.json()["code"] == "current_password_incorrect"
    assert login(BUYER_A, PASSWORD).status_code == 200  # unchanged
    assert len(platform_events("auth.password_change_failed")) == 1


def test_password_change_is_locked_after_repeated_wrong_current_passwords(world: World) -> None:
    access = login(BUYER_A).json()["access_token"]
    codes = [change(access, "nope", NEW_PASSWORD).json()["code"] for _ in range(6)]
    assert codes[:4] == ["current_password_incorrect"] * 4
    assert codes[4] == codes[5] == "account_locked"
    assert change(access, PASSWORD, NEW_PASSWORD).json()["code"] == "account_locked"


@pytest.mark.parametrize(
    ("password", "code"),
    [
        ("short1A", "password_too_short"),
        ("password1234", "password_too_common"),
        ("83740192837401", "password_entirely_numeric"),
        ("buyer-a@example", "password_too_similar"),
    ],
)
def test_password_validators_give_machine_readable_codes(
    world: World, password: str, code: str
) -> None:
    access = login(BUYER_A).json()["access_token"]
    response = change(access, PASSWORD, password)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "password_invalid"
    assert code in {e["code"] for e in body["errors"]}
    assert all(e["message"] for e in body["errors"])
    assert login(BUYER_A, PASSWORD).status_code == 200  # nothing changed


def test_password_must_change(world: World) -> None:
    access = login(BUYER_A).json()["access_token"]
    assert change(access, PASSWORD, PASSWORD).json()["code"] == "password_unchanged"


def test_tenantless_user_can_change_their_password(world: World) -> None:
    access = login(NOBODY).json()["access_token"]
    assert change(access, PASSWORD, NEW_PASSWORD).status_code == 200


def test_password_change_requires_authentication(world: World) -> None:
    response = post(APIClient(), "password-change", {"current_password": "a", "new_password": "b"})
    assert response.status_code == 401


# ---- password reset ----------------------------------------------------------------------------


def reset_request(email: str, **extra: Any) -> Any:
    return post(APIClient(), "password-reset", {"email": email}, **extra)


def link_parts(body: str) -> tuple[str, str]:
    fragment = body.split("#", 1)[1].split()[0]
    params = dict(p.split("=", 1) for p in fragment.split("&"))
    return params["uid"], params["token"]


def confirm(uid: str, token: str, password: str = NEW_PASSWORD, **extra: Any) -> Any:
    return post(
        APIClient(),
        "password-reset-confirm",
        {"uid": uid, "token": token, "new_password": password},
        **extra,
    )


def test_reset_request_answers_identically_for_known_and_unknown_emails(world: World) -> None:
    known = reset_request(BUYER_A)
    unknown = reset_request(UNKNOWN)
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json() == {"status": "accepted"}
    assert sorted(k for k, _ in known.items()) == sorted(k for k, _ in unknown.items())
    assert len(mail.outbox) == 1 and mail.outbox[0].to == [BUYER_A]
    User.objects.create_user("off@example.com", PASSWORD, is_active=False)
    assert reset_request("off@example.com").json() == known.json()
    assert len(mail.outbox) == 1  # nothing sent to an inactive account


def test_reset_request_audit_events_hold_no_email(world: World) -> None:
    reset_request(BUYER_A)
    reset_request(UNKNOWN)
    assert platform_events("auth.password_reset_requested")[0].payload == {}
    ignored = platform_events("auth.password_reset_ignored")
    assert [e.payload for e in ignored] == [{"reason": "unknown_or_inactive"}]
    assert "ghost" not in json.dumps([ignored[0].payload, ignored[0].target_id])


def test_reset_link_is_a_fragment_and_single_use(world: World) -> None:
    reset_request(BUYER_A)
    body = str(mail.outbox[0].body)
    assert "#uid=" in body and "?token" not in body  # fragments are never sent to a server
    uid, token = link_parts(body)
    ok = confirm(uid, token)
    assert ok.status_code == 200 and ok.json() == {"status": "password_reset"}
    again = confirm(uid, token, "An0ther-Str0ng-Pass!")
    assert again.status_code == 400 and again.json()["code"] == "invalid_reset_token"
    assert login(BUYER_A, NEW_PASSWORD).status_code == 200
    assert len(platform_events("auth.password_reset_completed")) == 1
    assert len(platform_events("auth.password_reset_rejected")) == 1


def test_reset_link_expires(world: World, clock: Clock) -> None:
    reset_request(BUYER_A)
    uid, token = link_parts(str(mail.outbox[0].body))
    clock.advance(3600 + 5)
    response = confirm(uid, token)
    assert response.status_code == 400 and response.json()["code"] == "invalid_reset_token"
    assert login(BUYER_A, PASSWORD).status_code == 200  # password untouched


def test_reset_link_still_valid_just_before_expiry(world: World, clock: Clock) -> None:
    reset_request(BUYER_A)
    uid, token = link_parts(str(mail.outbox[0].body))
    clock.advance(3500)
    assert confirm(uid, token).status_code == 200


@pytest.mark.parametrize("uid", ["!!", "MQ", "zzzz", "../../1", "MTAwMDAwMA"])
def test_reset_confirm_with_a_bad_uid_is_the_same_error(world: World, uid: str) -> None:
    response = confirm(uid, "abc-123")
    assert response.status_code == 400 and response.json()["code"] == "invalid_reset_token"


def test_reset_confirm_with_a_token_for_another_user_fails(world: World) -> None:
    reset_request(BUYER_A)
    uid, token = link_parts(str(mail.outbox[0].body))
    other = str(world.b.users["buyer"].pk).encode()
    other_uid = base64.urlsafe_b64encode(other).decode().strip("=")
    assert confirm(other_uid, token).json()["code"] == "invalid_reset_token"
    assert confirm(uid, token + "x").json()["code"] == "invalid_reset_token"


def test_reset_revokes_all_tokens(world: World) -> None:
    existing = login(BUYER_A)
    reset_request(BUYER_A)
    confirm(*link_parts(str(mail.outbox[0].body)))
    assert me(existing.json()["access_token"]).status_code == 401
    assert refresh(refresh_cookie(existing)).status_code == 401


def test_reset_enforces_the_password_validators_and_keeps_the_link(world: World) -> None:
    reset_request(BUYER_A)
    uid, token = link_parts(str(mail.outbox[0].body))
    weak = confirm(uid, token, "123")
    assert weak.status_code == 400 and weak.json()["code"] == "password_invalid"
    assert confirm(uid, token).status_code == 200  # a rejected password does not burn the link


def test_login_after_requesting_a_reset_invalidates_the_link(world: World) -> None:
    reset_request(BUYER_A)
    uid, token = link_parts(str(mail.outbox[0].body))
    login(BUYER_A)  # last_login changes, which is part of Django's token hash
    assert confirm(uid, token).json()["code"] == "invalid_reset_token"


def test_reset_request_rate_limits_per_account_and_per_ip(world: World) -> None:
    for _ in range(3):
        assert reset_request(BUYER_A).status_code == 202
    blocked = reset_request(BUYER_A)
    assert blocked.status_code == 429 and blocked.json()["code"] == "rate_limited"
    for _ in range(3):  # the same limit for an email that does not exist: no oracle
        assert reset_request(UNKNOWN).status_code == 202
    assert reset_request(UNKNOWN).status_code == 429
    for i in range(2):  # per IP: 10 per hour in total, and refused calls count too (8 so far)
        assert reset_request(f"x{i}@example.com").status_code == 202
    assert reset_request("last@example.com").status_code == 429
    assert reset_request("last@example.com", REMOTE_ADDR="10.1.1.1").status_code == 202


def test_reset_confirm_is_rate_limited_per_ip(world: World) -> None:
    for _ in range(20):
        assert confirm("MQ", "bad-token").status_code == 400
    blocked = confirm("MQ", "bad-token")
    assert blocked.status_code == 429 and blocked.json()["code"] == "rate_limited"


def test_email_failure_is_logged_audited_and_does_not_change_the_answer(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import accounts.tasks as tasks  # S2-27: the email is sent by a Celery task (eager in tests)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise ConnectionRefusedError(f"cannot reach smtp for {BUYER_A}")

    monkeypatch.setattr(tasks, "send_mail", broken)
    response = reset_request(BUYER_A)
    assert response.status_code == 202 and response.json() == {"status": "accepted"}
    assert len(platform_events("auth.password_reset_email_failed")) == 1
    assert "ConnectionRefusedError" in caplog.text
    assert BUYER_A not in caplog.text  # the exception message could hold the address


def test_reset_email_is_in_the_users_language_and_nothing_sensitive_is_logged(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    User.objects.filter(pk=world.a.users["buyer"].pk).update(locale="es")
    with caplog.at_level("DEBUG"):
        reset_request(BUYER_A)
        login(BUYER_A, "wrong")
    message = mail.outbox[0]
    assert message.subject == "Restablece tu contraseña"
    assert "Hemos recibido una solicitud" in message.body and "60 minutos" in message.body
    _, token = link_parts(str(message.body))
    assert token not in caplog.text and PASSWORD not in caplog.text
    assert "wrong" not in caplog.text and BUYER_A not in caplog.text


def test_reset_email_defaults_to_english(world: World) -> None:
    reset_request(BUYER_A)
    assert mail.outbox[0].subject == "Reset your password"
    assert "expires in 60 minutes" in mail.outbox[0].body


# ---- i18n of responses -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "detail"),
    [
        ("es", "El correo electrónico o la contraseña no son correctos."),
        ("en", "The email or password is not correct."),
        ("es-MX,es;q=0.9", "El correo electrónico o la contraseña no son correctos."),
        ("fr", "The email or password is not correct."),  # unsupported: the default
        (None, "The email or password is not correct."),
    ],
)
def test_error_messages_follow_accept_language_and_codes_do_not(
    world: World, language: str | None, detail: str
) -> None:
    extra: dict[str, Any] = {"HTTP_ACCEPT_LANGUAGE": language} if language else {}
    body = login(BUYER_A, "wrong", **extra).json()
    assert body["code"] == "invalid_credentials"  # stable in every language
    assert body["detail"] == detail


def test_validation_messages_and_lockout_are_translated(world: World) -> None:
    bad = login("nope", HTTP_ACCEPT_LANGUAGE="es").json()
    assert bad["detail"] == "La solicitud no es válida."
    assert bad["errors"]["email"][0]["message"] == (
        "Introduce una dirección de correo electrónico válida."
    )
    locked = _fail(BUYER_A, 5, HTTP_ACCEPT_LANGUAGE="es")[-1]
    assert locked.json()["detail"].startswith("Demasiados intentos")
    assert locked["Content-Language"] == "es"


def test_password_validator_messages_are_translated(world: World) -> None:
    client = bearer(login(BUYER_A).json()["access_token"])
    response = client.post(
        reverse("accounts:password-change"),
        {"current_password": PASSWORD, "new_password": "short1A"},
        format="json",
        HTTP_ACCEPT_LANGUAGE="es",
    )
    assert "demasiado corta" in response.json()["errors"][0]["message"]


def test_unauthenticated_message_is_translated(world: World) -> None:
    anonymous = APIClient().get(reverse("accounts:me"), HTTP_ACCEPT_LANGUAGE="es")
    assert anonymous.json()["code"] == "not_authenticated"
    assert anonymous.json()["detail"] != "Authentication credentials were not provided."


# ---- S2-01 security review: F1 (malformed bearer tokens are 401, never 500) ----------------------


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _bearer_status(value: str) -> int:
    client = APIClient()  # raise_request_exception is on: a 500 would raise here
    response = client.get(reverse("accounts:me"), HTTP_AUTHORIZATION=f"Bearer {value}")
    assert response.json()["code"] in {"token_invalid", "token_expired"}
    return int(response.status_code)


def test_f1_reproducers_return_401() -> None:
    header = _b64(b'{"alg":"HS256","typ":"JWT","kid":"k1"}')
    assert _bearer_status(f"{_b64(b'[' * 2200)}.{_b64(b'{}')}.AAAA") == 401  # recursion
    assert _bearer_status(f"{header}.é.AAAA") == 401  # non-ASCII body segment, known kid
    assert _bearer_status(f"{header}.{_b64(b'{}')}.é") == 401
    assert _bearer_status("." * 3000) == 401
    assert _bearer_status("a" * 5000) == 401


def test_f1_fuzzed_bearer_tokens_never_cause_a_500(world: World) -> None:
    import random

    rng = random.Random(7)  # noqa: S311 - fixed seed
    good = login(BUYER_A).json()["access_token"]
    alphabet = 'abcXYZ019-_=.+/ é[]{}",'
    for _ in range(400):
        kind = rng.randrange(4)
        if kind == 0:
            value = "".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 600)))
        elif kind == 1:
            value = good[: rng.randrange(1, len(good))]
        elif kind == 2:
            chars = list(good)
            chars[rng.randrange(len(chars))] = rng.choice(alphabet)
            value = "".join(chars)
        else:
            value = ".".join(_b64(rng.randbytes(rng.randrange(0, 30))) for _ in range(3))
        if value == good:
            continue
        client = APIClient()
        response = client.get(reverse("accounts:me"), HTTP_AUTHORIZATION=f"Bearer {value}")
        assert response.status_code == 401, value


# ---- review F10: JSON only, Origin check on login and reset ----


@pytest.mark.parametrize("name", ["login", "password-reset", "password-reset-confirm"])
def test_f10_form_and_multipart_bodies_are_refused(world: World, name: str) -> None:
    url = reverse(f"accounts:{name}")
    for content in ("application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
        response = APIClient().post(url, data="email=a%40b.com&password=x", content_type=content)
        assert response.status_code == 415
        assert response.json()["code"] == "unsupported_media_type"


@pytest.mark.parametrize("name", ["login", "password-reset", "password-reset-confirm"])
def test_f10_a_foreign_origin_is_refused_before_anything_is_counted(
    world: World, name: str
) -> None:
    url = reverse(f"accounts:{name}")
    body = {"email": BUYER_A, "password": PASSWORD, "uid": "MQ", "token": "t", "new_password": "x"}
    response = APIClient().post(url, body, format="json", HTTP_ORIGIN="https://evil.example")
    assert response.status_code == 403 and response.json()["code"] == "origin_not_allowed"
    assert not AuthThrottle.objects.exists()
    allowed = APIClient().post(url, body, format="json", HTTP_ORIGIN="http://localhost:5173")
    assert allowed.status_code != 403


def test_f10_a_request_without_origin_is_allowed_for_non_browser_clients(world: World) -> None:
    assert login(BUYER_A).status_code == 200  # documented choice, listed in the PR


# ---- review: smaller items ----


def test_me_is_not_cached(world: World) -> None:
    assert me(login(BUYER_A).json()["access_token"])["Cache-Control"] == "no-store"


def test_completing_a_reset_lifts_the_login_lock(world: World) -> None:
    _fail(BUYER_A, 5)
    assert login(BUYER_A).status_code == 429
    reset_request(BUYER_A)
    assert confirm(*link_parts(str(mail.outbox[0].body))).status_code == 200
    assert login(BUYER_A, NEW_PASSWORD).status_code == 200
