"""S2-27: login lockout per (account, client network) plus an account-wide ceiling.

Owner decision 2026-12-23 ("Bloquear por cuenta mas IPs"). Defaults under test: 5 failures of
one account from one network lock it for that network for 15 minutes; 20 failures across all
networks lock it everywhere for 15 minutes; wrong MFA codes count the same way; a completed
password reset clears both. The client address comes from the trusted-proxy rule only.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from accounts import lockout, throttle
from accounts.models import AuthThrottle
from django.core import mail
from django.test import RequestFactory
from rest_framework.test import APIClient

from tests.auth_helpers import login, platform_events, post, tenant_events
from tests.conftest import Clock
from tests.harness.world import World
from tests.mfa_helpers import code_for, enable_mfa

pytestmark = pytest.mark.django_db

ADMIN_A = "admin-a@example.com"
UNKNOWN = "ghost@example.com"
NEW_PASSWORD = "Tr0ub4dor&3-horse-staple"  # noqa: S105 - test value


def fail(email: str, n: int, ip: str, **extra: Any) -> list[Any]:
    return [login(email, "wrong", REMOTE_ADDR=ip, **extra) for _ in range(n)]


def codes(responses: list[Any]) -> list[tuple[int, str]]:
    return [(r.status_code, r.json().get("code", "ok")) for r in responses]


def locks(world: World, scope: str) -> list[Any]:
    return [
        e
        for e in tenant_events(world.a.tenant, "auth.account_locked")
        if e.payload["scope"] == scope
    ]


# ---- per (account, network) ---------------------------------------------------------------


def test_five_failures_from_one_address_lock_that_pair(world: World) -> None:
    results = fail(ADMIN_A, 5, "198.51.100.1")
    assert [r.status_code for r in results[:4]] == [401] * 4
    last = results[4]
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert last["Retry-After"] == "900" and last.json()["retry_after"] == 900
    right = login(ADMIN_A, REMOTE_ADDR="198.51.100.1")  # right password, same address
    assert right.status_code == 429 and right.json()["code"] == "account_locked"
    assert "access_token" not in right.json()


def test_another_address_is_not_locked(world: World) -> None:
    fail(ADMIN_A, 5, "198.51.100.1")
    assert login(ADMIN_A, REMOTE_ADDR="198.51.100.2").status_code == 200
    # ... and that success does not lift the attacker's lock on their own address.
    assert login(ADMIN_A, REMOTE_ADDR="198.51.100.1").status_code == 429


def test_the_pair_lock_is_audited_once_with_its_scope(world: World) -> None:
    fail(ADMIN_A, 7, "198.51.100.1")
    events = locks(world, "account_ip")
    assert len(events) == 1 and events[0].payload == {"lockout_seconds": 900, "scope": "account_ip"}
    assert locks(world, "account") == []
    assert "198.51" not in json.dumps(events[0].payload)


def test_pair_lock_expires(world: World, clock: Clock) -> None:
    fail(ADMIN_A, 5, "198.51.100.1")
    clock.advance(899)
    assert login(ADMIN_A, REMOTE_ADDR="198.51.100.1").status_code == 429
    clock.advance(2)
    assert login(ADMIN_A, REMOTE_ADDR="198.51.100.1").status_code == 200


def test_ipv6_counts_by_its_64_network(world: World) -> None:
    for i in range(1, 6):
        login(ADMIN_A, "wrong", REMOTE_ADDR=f"2001:db8:1:2::{i:x}")
    same_64 = login(ADMIN_A, REMOTE_ADDR="2001:db8:1:2:ffff:ffff:ffff:ffff")
    assert same_64.status_code == 429 and same_64.json()["code"] == "account_locked"
    assert login(ADMIN_A, REMOTE_ADDR="2001:db8:1:3::1").status_code == 200  # next /64


def test_network_bucket_rules(settings: Any) -> None:
    assert throttle.network_bucket("203.0.113.9") == "203.0.113.9"
    assert throttle.network_bucket("2001:db8:aa:bb:1:2:3:4") == "2001:db8:aa:bb::/64"
    assert throttle.network_bucket("::ffff:203.0.113.9") == "203.0.113.9"
    assert throttle.network_bucket("not-an-ip") == "raw:not-an-ip"  # opaque, never rewritten
    settings.AUTH_IPV6_PREFIX = 56
    assert throttle.network_bucket("2001:db8:aa:bbcc:1:2:3:4") == "2001:db8:aa:bb00::/56"


# ---- account-wide ceiling -----------------------------------------------------------------


def test_twenty_failures_across_addresses_lock_the_account_everywhere(world: World) -> None:
    for n in range(1, 4):
        assert codes(fail(ADMIN_A, 5, f"198.51.100.{n}"))[-1] == (429, "account_locked")
    last_four = fail(ADMIN_A, 5, "198.51.100.4")
    assert codes(last_four)[-1] == (429, "account_locked")  # the 20th failure
    fresh = login(ADMIN_A, REMOTE_ADDR="203.0.113.77")  # never failed from here
    assert fresh.status_code == 429 and fresh.json()["code"] == "account_locked"
    assert fresh["Retry-After"] == "900"
    assert len(locks(world, "account")) == 1
    assert len(locks(world, "account_ip")) == 4


def test_the_ceiling_lock_expires_and_refused_attempts_do_not_extend_it(
    world: World, clock: Clock
) -> None:
    for n in range(1, 5):
        fail(ADMIN_A, 5, f"198.51.100.{n}")
    for _ in range(5):  # refused while locked: not counted, no pair lock builds up
        assert login(ADMIN_A, REMOTE_ADDR="203.0.113.1").status_code == 429
    clock.advance(901)
    assert login(ADMIN_A, REMOTE_ADDR="203.0.113.1").status_code == 200


def test_a_locked_pair_cannot_push_the_ceiling(world: World) -> None:
    fail(ADMIN_A, 5, "198.51.100.1")  # pair locked
    fail(ADMIN_A, 15, "198.51.100.1")  # refused at the pair: ceiling untouched
    row = AuthThrottle.objects.get(
        scope="login_account", key_hash=throttle.key_hash("login_account", ADMIN_A)
    )
    assert row.count == 5 and row.locked_until is None


def test_a_success_neither_counts_on_nor_clears_the_ceiling(world: World) -> None:
    for n in range(1, 4):
        fail(ADMIN_A, 5, f"198.51.100.{n}")  # 15 failures
    fail(ADMIN_A, 4, "198.51.100.4")  # 19
    for n in range(30):  # many good logins from many places: none uses a ceiling slot
        assert login(ADMIN_A, REMOTE_ADDR=f"203.0.113.{n}").status_code == 200
    last = login(ADMIN_A, "wrong", REMOTE_ADDR="203.0.113.200")  # the 20th failure
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert login(ADMIN_A, REMOTE_ADDR="203.0.113.1").status_code == 429


def test_unknown_and_known_emails_behave_identically_through_both_locks(world: World) -> None:
    def run(email: str) -> list[Any]:
        out = []
        for n in range(1, 6):
            for response in fail(email, 5, f"192.0.2.{n}"):
                out.append((response.status_code, response.json(), response.get("Retry-After")))
        return out

    assert run(ADMIN_A) == run(UNKNOWN)


# ---- password reset clears the locks ------------------------------------------------------


def _reset(email: str) -> None:
    post(APIClient(), "password-reset", {"email": email})
    body = str(mail.outbox[-1].body)
    fragment = body.split("#", 1)[1].split()[0]
    parts = dict(p.split("=", 1) for p in fragment.split("&"))
    response = post(
        APIClient(),
        "password-reset-confirm",
        {"uid": parts["uid"], "token": parts["token"], "new_password": NEW_PASSWORD},
    )
    assert response.status_code == 200


def test_completing_a_reset_clears_every_lock_of_the_account(world: World) -> None:
    for n in range(1, 5):
        fail(ADMIN_A, 5, f"198.51.100.{n}")  # four pairs and the ceiling locked
    fail("buyer-a@example.com", 5, "198.51.100.1")  # another account, locked too
    _reset(ADMIN_A)
    for n in range(1, 5):
        assert login(ADMIN_A, NEW_PASSWORD, REMOTE_ADDR=f"198.51.100.{n}").status_code == 200
    assert login("buyer-a@example.com", REMOTE_ADDR="198.51.100.1").status_code == 429


def test_clear_account_touches_only_that_account(world: World) -> None:
    lockout.begin(ADMIN_A, "198.51.100.1")
    lockout.begin(UNKNOWN, "198.51.100.1")
    lockout.clear_account(ADMIN_A)
    rows = {r.subject_hash: r.count for r in AuthThrottle.objects.filter(scope="login_pair")}
    assert rows[throttle.subject_hash(ADMIN_A)] == 0
    assert rows[throttle.subject_hash(UNKNOWN)] == 1


# ---- MFA codes count the same way ---------------------------------------------------------


def _wrong(secret: str) -> str:
    right = code_for(secret)
    return "000000" if right != "000000" else "111111"


def _verify(challenge: str, code: str, ip: str) -> Any:
    return post(APIClient(), "mfa-verify", {"challenge": challenge, "code": code}, REMOTE_ADDR=ip)


def test_wrong_mfa_codes_lock_the_pair_and_not_other_addresses(world: World) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    challenge = login(buyer.email, REMOTE_ADDR="198.51.100.1").json()["challenge"]
    seen = [_verify(challenge, _wrong(secret), "198.51.100.1") for _ in range(4)]
    assert codes(seen)[-1] == (429, "account_locked")  # password slot + 4 codes = 5
    assert _verify(challenge, code_for(secret), "198.51.100.1").status_code == 429
    other = login(buyer.email, REMOTE_ADDR="198.51.100.2").json()["challenge"]
    assert _verify(other, code_for(secret), "198.51.100.2").status_code == 200


def test_wrong_mfa_codes_count_on_the_ceiling(world: World, settings: Any) -> None:
    settings.AUTH_THROTTLES = {
        **settings.AUTH_THROTTLES,
        "login_pair": {"limit": 3, "window": 900},
        "login_account": {"limit": 4, "window": 900},
    }
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    for ip in ("198.51.100.1", "198.51.100.2"):
        challenge = login(buyer.email, REMOTE_ADDR=ip).json()["challenge"]
        _verify(challenge, _wrong(secret), ip)
        _verify(challenge, _wrong(secret), ip)
    # Four wrong codes from two addresses: the ceiling is reached, a third address is refused.
    response = login(buyer.email, REMOTE_ADDR="198.51.100.3")
    assert response.status_code == 429 and response.json()["code"] == "account_locked"
    assert len(locks(world, "account")) == 1


# ---- the client address comes from the trusted-proxy rule only ----------------------------


def test_forwarded_header_is_ignored_without_trusted_proxies(world: World) -> None:
    for i in range(5):
        login(ADMIN_A, "wrong", REMOTE_ADDR="198.51.100.1", HTTP_X_FORWARDED_FOR=f"1.1.1.{i}")
    spoof = login(ADMIN_A, REMOTE_ADDR="198.51.100.1", HTTP_X_FORWARDED_FOR="9.9.9.9")
    assert spoof.status_code == 429 and spoof.json()["code"] == "account_locked"


def test_spoofed_left_entries_are_ignored_behind_one_proxy(world: World, settings: Any) -> None:
    settings.AUTH_TRUSTED_PROXY_COUNT = 1
    for i in range(5):  # the client changes what it sends; the proxy appends the real peer
        login(ADMIN_A, "wrong", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR=f"6.6.6.{i}, 7.7.7.7")
    spoof = login(ADMIN_A, REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="8.8.8.8, 7.7.7.7")
    assert spoof.status_code == 429 and spoof.json()["code"] == "account_locked"
    other = login(ADMIN_A, REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="7.7.7.8")
    assert other.status_code == 200  # a different real client


def test_client_bucket_uses_the_trusted_hop(settings: Any) -> None:
    request = RequestFactory().get(
        "/", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="2001:db8::1, 2001:db8:5:6::9"
    )
    assert throttle.client_bucket(request) == "10.0.0.2"
    settings.AUTH_TRUSTED_PROXY_COUNT = 1
    assert throttle.client_bucket(request) == "2001:db8:5:6::/64"


# ---- settings guard -----------------------------------------------------------------------


def test_the_ceiling_must_be_above_the_pair_limit() -> None:
    import config.settings as real

    assert (
        0
        < real.AUTH_THROTTLES["login_pair"]["limit"]
        < real.AUTH_THROTTLES["login_account"]["limit"]
    )
    assert real.AUTH_THROTTLES["login_pair"] == {"limit": 5, "window": 900}
    assert real.AUTH_THROTTLES["login_account"] == {"limit": 20, "window": 900}
    assert real.AUTH_LOCKOUT_SECONDS == real.AUTH_ACCOUNT_LOCKOUT_SECONDS == 900
    assert real.AUTH_IPV6_PREFIX == 64


def test_platform_unknown_lock_events_carry_no_identity(world: World) -> None:
    fail(UNKNOWN, 5, "198.51.100.9")
    events = platform_events("auth.account_locked")
    assert len(events) == 1 and events[0].target_id == "" and events[0].actor_id is None
    assert "ghost" not in json.dumps(events[0].payload)
