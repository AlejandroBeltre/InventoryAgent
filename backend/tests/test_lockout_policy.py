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
from accounts import lockout, login_failures, throttle
from accounts.models import AuthThrottle
from django.core import mail
from django.test import RequestFactory
from rest_framework.test import APIClient

from tests.auth_helpers import login, platform_events, post, tenant_events
from tests.conftest import Clock
from tests.harness.world import World
from tests.mfa_helpers import code_for, enable_mfa

pytestmark = pytest.mark.django_db

BUYER_A = "buyer-a@example.com"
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
    results = fail(BUYER_A, 5, "198.51.100.1")
    assert [r.status_code for r in results[:4]] == [401] * 4
    last = results[4]
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert last["Retry-After"] == "900" and last.json()["retry_after"] == 900
    right = login(BUYER_A, REMOTE_ADDR="198.51.100.1")  # right password, same address
    assert right.status_code == 429 and right.json()["code"] == "account_locked"
    assert "access_token" not in right.json()


def test_another_address_is_not_locked(world: World) -> None:
    fail(BUYER_A, 5, "198.51.100.1")
    assert login(BUYER_A, REMOTE_ADDR="198.51.100.2").status_code == 200
    # ... and that success does not lift the attacker's lock on their own address.
    assert login(BUYER_A, REMOTE_ADDR="198.51.100.1").status_code == 429


def test_the_pair_lock_is_audited_once_with_its_scope(world: World) -> None:
    fail(BUYER_A, 7, "198.51.100.1")
    events = locks(world, "account_ip")
    assert len(events) == 1 and events[0].payload == {"lockout_seconds": 900, "scope": "account_ip"}
    assert locks(world, "account") == []
    assert "198.51" not in json.dumps(events[0].payload)


def test_pair_lock_expires(world: World, clock: Clock) -> None:
    fail(BUYER_A, 5, "198.51.100.1")
    clock.advance(899)
    assert login(BUYER_A, REMOTE_ADDR="198.51.100.1").status_code == 429
    clock.advance(2)
    assert login(BUYER_A, REMOTE_ADDR="198.51.100.1").status_code == 200


def test_ipv6_counts_by_its_64_network(world: World) -> None:
    for i in range(1, 6):
        login(BUYER_A, "wrong", REMOTE_ADDR=f"2001:db8:1:2::{i:x}")
    same_64 = login(BUYER_A, REMOTE_ADDR="2001:db8:1:2:ffff:ffff:ffff:ffff")
    assert same_64.status_code == 429 and same_64.json()["code"] == "account_locked"
    assert login(BUYER_A, REMOTE_ADDR="2001:db8:1:3::1").status_code == 200  # next /64


def test_network_bucket_rules(settings: Any) -> None:
    assert throttle.network_bucket("203.0.113.9") == "203.0.113.9"
    assert throttle.network_bucket("2001:db8:aa:bb:1:2:3:4") == "2001:db8:aa:bb::/64"
    assert throttle.network_bucket("::ffff:203.0.113.9") == "203.0.113.9"
    assert throttle.network_bucket("203.0.113.9:8080") == "203.0.113.9"  # proxy added a port
    assert throttle.network_bucket("[2001:db8:aa:bb::1]:443") == "2001:db8:aa:bb::/64"
    assert throttle.network_bucket("[2001:db8:aa:bb::1]") == "2001:db8:aa:bb::/64"
    settings.AUTH_IPV6_PREFIX = 56
    assert throttle.network_bucket("2001:db8:aa:bbcc:1:2:3:4") == "2001:db8:aa:bb00::/56"


# ---- account-wide ceiling -----------------------------------------------------------------


def test_twenty_failures_across_addresses_lock_the_account_everywhere(world: World) -> None:
    for n in range(1, 4):
        assert codes(fail(BUYER_A, 5, f"198.51.100.{n}"))[-1] == (429, "account_locked")
    last_four = fail(BUYER_A, 5, "198.51.100.4")
    assert codes(last_four)[-1] == (429, "account_locked")  # the 20th failure
    fresh = login(BUYER_A, REMOTE_ADDR="203.0.113.77")  # never failed from here
    assert fresh.status_code == 429 and fresh.json()["code"] == "account_locked"
    assert fresh["Retry-After"] == "900"
    assert len(locks(world, "account")) == 1
    assert len(locks(world, "account_ip")) == 4


def test_the_ceiling_lock_expires_and_refused_attempts_do_not_extend_it(
    world: World, clock: Clock
) -> None:
    for n in range(1, 5):
        fail(BUYER_A, 5, f"198.51.100.{n}")
    for _ in range(5):  # refused while locked: not counted, no pair lock builds up
        assert login(BUYER_A, REMOTE_ADDR="203.0.113.1").status_code == 429
    clock.advance(901)
    assert login(BUYER_A, REMOTE_ADDR="203.0.113.1").status_code == 200


def test_a_locked_pair_cannot_push_the_ceiling(world: World) -> None:
    fail(BUYER_A, 5, "198.51.100.1")  # pair locked
    fail(BUYER_A, 15, "198.51.100.1")  # refused at the pair: ceiling untouched
    row = AuthThrottle.objects.get(
        scope="login_account", key_hash=throttle.key_hash("login_account", BUYER_A)
    )
    assert row.count == 5 and row.locked_until is None


def test_a_success_neither_counts_on_nor_clears_the_ceiling(world: World) -> None:
    for n in range(1, 4):
        fail(BUYER_A, 5, f"198.51.100.{n}")  # 15 failures
    fail(BUYER_A, 4, "198.51.100.4")  # 19
    for n in range(30):  # many good logins from many places: none uses a ceiling slot
        assert login(BUYER_A, REMOTE_ADDR=f"203.0.113.{n}").status_code == 200
    last = login(BUYER_A, "wrong", REMOTE_ADDR="203.0.113.200")  # the 20th failure
    assert last.status_code == 429 and last.json()["code"] == "account_locked"
    assert login(BUYER_A, REMOTE_ADDR="203.0.113.1").status_code == 429


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Stop the clock: django.utils.timezone.now returns one fixed instant for the whole test.
    It is the only time source of accounts.throttle, accounts.lockout and
    accounts.login_failures (they never read time.time, monotonic or datetime.now), so every
    remaining lock time is exact, however slow the machine is."""
    from django.utils import timezone

    instant = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: instant)
    return instant


def test_unknown_and_known_emails_behave_identically_through_both_locks(
    world: World, frozen_now: Any
) -> None:
    def run(email: str) -> list[Any]:
        out = []
        for n in range(1, 6):
            for response in fail(email, 5, f"192.0.2.{n}"):
                body = response.json()
                header = response.get("Retry-After")
                assert header == (str(body["retry_after"]) if "retry_after" in body else None)
                out.append((response.status_code, body, header))
        return out

    known = run(BUYER_A)
    unknown = run(UNKNOWN)
    assert known == unknown  # status, whole body (retry_after included) and header, exactly
    assert any(r[0] == 429 and r[1]["retry_after"] == 900 for r in known)  # time is frozen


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
        fail(BUYER_A, 5, f"198.51.100.{n}")  # four pairs and the ceiling locked
    fail("viewer-a@example.com", 5, "198.51.100.1")  # another account, locked too
    _reset(BUYER_A)
    for n in range(1, 5):
        assert login(BUYER_A, NEW_PASSWORD, REMOTE_ADDR=f"198.51.100.{n}").status_code == 200
    assert login("viewer-a@example.com", REMOTE_ADDR="198.51.100.1").status_code == 429


def test_clear_account_touches_only_that_account(world: World) -> None:
    lockout.begin(BUYER_A, "198.51.100.1")
    lockout.begin(UNKNOWN, "198.51.100.1")
    lockout.clear_account(BUYER_A)
    rows = {r.subject_hash: r.count for r in AuthThrottle.objects.filter(scope="login_pair")}
    assert rows[throttle.subject_hash(BUYER_A)] == 0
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
        login(BUYER_A, "wrong", REMOTE_ADDR="198.51.100.1", HTTP_X_FORWARDED_FOR=f"1.1.1.{i}")
    spoof = login(BUYER_A, REMOTE_ADDR="198.51.100.1", HTTP_X_FORWARDED_FOR="9.9.9.9")
    assert spoof.status_code == 429 and spoof.json()["code"] == "account_locked"


def test_spoofed_left_entries_are_ignored_behind_one_proxy(world: World, settings: Any) -> None:
    settings.AUTH_TRUSTED_PROXY_COUNT = 1
    for i in range(5):  # the client changes what it sends; the proxy appends the real peer
        login(BUYER_A, "wrong", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR=f"6.6.6.{i}, 7.7.7.7")
    spoof = login(BUYER_A, REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="8.8.8.8, 7.7.7.7")
    assert spoof.status_code == 429 and spoof.json()["code"] == "account_locked"
    other = login(BUYER_A, REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="7.7.7.8")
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


def test_platform_unknown_lock_events_carry_no_identity(world: World, clock: Clock) -> None:
    """S2-27 review F1: a lock of an email with no account is NOT written at once; it is
    counted in the per-window summary, with no identity and only the network prefix."""
    fail(UNKNOWN, 5, "198.51.100.9")
    assert platform_events("auth.account_locked") == []
    clock.advance(901)
    login_failures.flush_all()
    locks_ = [
        e
        for e in platform_events("auth.login_failed")
        if e.payload["reason"] == "locked_account_ip"
    ]
    assert len(locks_) == 1 and locks_[0].payload["count"] == 1
    assert locks_[0].target_id == "" and locks_[0].actor_id is None
    assert "ghost" not in json.dumps(locks_[0].payload)


def test_many_unknown_emails_locked_from_one_24_write_a_constant_number_of_rows(
    world: World, clock: Clock
) -> None:
    """N unknown emails x 5 failures each, from M addresses in one /24: per window the audit
    log gets one failure summary and one lock summary, whatever N and M are."""
    from accounts.models import User
    from audit.models import PlatformAuditEvent
    from django.utils import timezone

    clock.advance(900 - timezone.now().timestamp() % 900 + 1)  # start of a fresh window
    operator = User.objects.create_user("operator-count@example.com", "pw-for-tests-only")

    def platform_rows() -> int:
        return PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).count()

    before = platform_rows()
    for address in range(1, 11):  # M = 10 addresses, 4 emails each (the per-IP limit is 20)
        for n in range(4):
            results = fail(f"random{address}-{n}@example.com", 5, f"203.0.113.{address}")
            assert results[-1].json()["code"] == "account_locked"
    assert platform_rows() == before  # nothing written at once
    clock.advance(901)
    login_failures.flush_all()
    written = platform_rows() - before
    assert written == 2  # one failure summary, one lock summary
    summaries = {
        e.payload["reason"]: e.payload["count"] for e in platform_events("auth.login_failed")
    }
    assert summaries == {"invalid_credentials": 200, "locked_account_ip": 40}


def test_known_account_lock_events_are_still_immediate(world: World) -> None:
    fail(BUYER_A, 5, "198.51.100.9")
    assert len(locks(world, "account_ip")) == 1


def test_unparseable_addresses_share_one_bucket_and_warn(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """S2-27 review F2: garbage never gets a fresh bucket per value (that would disable the
    per-network lock); it fails closed into one shared bucket, with a warning."""
    with caplog.at_level("WARNING"):
        for i in range(5):
            login(BUYER_A, "wrong", REMOTE_ADDR=f"garbage-{i}")
    blocked = login(BUYER_A, REMOTE_ADDR="other-garbage")
    assert blocked.status_code == 429 and blocked.json()["code"] == "account_locked"
    assert "could not be parsed" in caplog.text and "garbage" not in caplog.text
    assert throttle.network_bucket("example.com") == throttle.UNPARSEABLE_BUCKET
    assert throttle.network_bucket("1.2.3.4:http") == throttle.UNPARSEABLE_BUCKET
    assert throttle.network_bucket("[203.0.113.9]:80") == throttle.UNPARSEABLE_BUCKET
    assert throttle.network_bucket("[2001:db8::1]x") == throttle.UNPARSEABLE_BUCKET
    assert throttle.network_bucket("") == throttle.UNPARSEABLE_BUCKET


def test_a_proxy_that_appends_ports_keeps_the_per_network_lock(world: World, settings: Any) -> None:
    settings.AUTH_TRUSTED_PROXY_COUNT = 1
    for port in range(40000, 40005):  # a new source port on every connection
        login(BUYER_A, "wrong", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR=f"7.7.7.7:{port}")
    again = login(BUYER_A, REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="7.7.7.7:40100")
    assert again.status_code == 429 and again.json()["code"] == "account_locked"
    v6 = [
        login(BUYER_A, "wrong", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR=f"[2001:db8::1]:{p}")
        for p in range(5)
    ]
    assert v6[-1].json()["code"] == "account_locked"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("AUTH_LOGIN_FAILURE_FLUSH_BATCH = 50", "AUTH_LOGIN_FAILURE_FLUSH_BATCH = 0"),
        ("AUTH_LOGIN_FAILURE_FLUSH_BATCH = 50", "AUTH_LOGIN_FAILURE_FLUSH_BATCH = -1"),
        ("AUTH_LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60", "AUTH_LOGIN_FAILURE_WINDOW_SECONDS = 0"),
        (
            '"refresh_ip": {"limit": 600, "window": 15 * 60}',
            '"refresh_ip": {"limit": 600, "window": 0}',
        ),
    ],
)
def test_startup_refuses_non_positive_summary_and_throttle_settings(old: str, new: str) -> None:
    """S2-27 review F3: the settings module itself refuses these values at import."""
    from pathlib import Path

    import config.settings as real

    path = Path(real.__file__)
    source = path.read_text(encoding="utf-8")
    assert source.count(old) == 1
    namespace: dict[str, Any] = {"__file__": str(path), "__name__": "config.settings_probe"}
    with pytest.raises(RuntimeError, match="must be positive integers"):
        exec(compile(source.replace(old, new), str(path), "exec"), namespace)  # noqa: S102
