"""S2-01: the per-event-type payload allowlist of the platform audit log (hard gate, S2-17)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from audit import payloads
from audit.exceptions import InvalidAuditEvent
from audit.payloads import PAYLOAD_KEYS
from audit.services import _key_problem, record_event, record_platform_event
from django.db import transaction
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.sources import production_sources

pytestmark = pytest.mark.django_db

FAILED = {  # S2-27: the per-window summary of failed logins
    "reason": "invalid_credentials",
    "count": 3,
    "ip_prefix": "203.0.113.0/24",
    "first_failed_at": "2026-12-23T10:00:01+00:00",
    "last_failed_at": "2026-12-23T10:04:59+00:00",
}


def test_unknown_event_type_is_refused() -> None:
    with transaction.atomic(), pytest.raises(InvalidAuditEvent, match="no entry"):
        record_platform_event(event_type="made.up", actor=None)


def test_extra_and_missing_keys_are_refused() -> None:
    with transaction.atomic(), pytest.raises(InvalidAuditEvent, match="unexpected=\\['email'\\]"):
        record_platform_event(
            event_type="auth.login_failed",
            actor=None,
            payload={**FAILED, "email": "a@b.com"},
        )
    with transaction.atomic(), pytest.raises(InvalidAuditEvent, match="missing=\\['count'"):
        record_platform_event(event_type="auth.login_failed", actor=None, payload={"reason": "x"})
    with transaction.atomic(), pytest.raises(InvalidAuditEvent, match="unexpected"):
        record_platform_event(event_type="auth.login_succeeded", actor=None, payload={"x": 1})


@pytest.mark.parametrize("value", [{"a": 1}, [1], 1.5, object()])
def test_non_scalar_values_are_refused(value: Any) -> None:
    with transaction.atomic(), pytest.raises(InvalidAuditEvent):
        record_platform_event(
            event_type="auth.login_failed", actor=None, payload={**FAILED, "reason": value}
        )


def test_the_exact_payload_is_accepted() -> None:
    with transaction.atomic():
        event = record_platform_event(event_type="auth.login_failed", actor=None, payload=FAILED)
    assert event.payload == FAILED


def test_the_secret_tripwire_still_runs_after_the_allowlist() -> None:
    with transaction.atomic(), pytest.raises(InvalidAuditEvent, match="secret"):
        record_platform_event(
            event_type="auth.login_failed",
            actor=None,
            payload={**FAILED, "reason": "Bearer abcdefghijklmnop"},
        )


def test_no_listed_key_looks_like_a_secret_or_personal_data() -> None:
    keys = {k for keys in PAYLOAD_KEYS.values() for k in keys}
    # S2-02 added the MFA vocabulary: purpose, method, remaining, codes_issued, count.
    # S2-27 added the failed-login summary (ip_prefix, first/last_failed_at) and the lock scope.
    assert keys == {
        "user_id",
        "reason",
        "lockout_seconds",
        "scope",
        "all_devices",
        "purpose",
        "method",
        "remaining",
        "codes_issued",
        "with_link",  # S2-26
        "count",
        "ip_prefix",
        "first_failed_at",
        "last_failed_at",
        "currency",  # S4-03, with the next two: the fetch of public exchange rates
        "added",
        "corrected",
    }
    assert [k for k in keys if _key_problem(k)] == []
    assert not any(word in k for k in keys for word in ("email", "name", "token"))
    # The ONE network key (S2-27): a truncated prefix, /24 or /48, never a full address. The
    # owner accepted the PR #36 defaults, including these prefixes in the audit summary, on
    # 2026-12-23 ("Usemos las decisiones default"). Its form is enforced at write time
    # (audit.payloads.VALUE_RULES; test below).
    assert [k for k in keys if "ip" in k] == ["ip_prefix"]


@pytest.mark.parametrize(
    "value",
    [
        "203.0.113.7",  # an address
        "203.0.113.7/32",
        "203.0.113.0/25",
        "203.0.0.0/16",
        "203.0.113.5/24",  # host bits set
        "2001:db8::1",
        "2001:db8::1/128",
        "2001:db8::/64",
        "2001:DB8:1::/48",  # not canonical
        "unknown ",
        "",
        7,
    ],
)
def test_ip_prefix_values_other_than_a_24_or_48_network_are_refused(value: Any) -> None:
    with transaction.atomic(), pytest.raises(InvalidAuditEvent):
        record_platform_event(
            event_type="auth.login_failed", actor=None, payload={**FAILED, "ip_prefix": value}
        )


@pytest.mark.parametrize("value", ["unknown", "203.0.113.0/24", "2001:db8:1::/48"])
def test_ip_prefix_accepts_exactly_the_three_forms(value: str) -> None:
    with transaction.atomic():
        event = record_platform_event(
            event_type="auth.login_failed", actor=None, payload={**FAILED, "ip_prefix": value}
        )
    assert event.payload["ip_prefix"] == value


def test_every_event_type_is_dotted_lowercase_and_listed_once() -> None:
    from audit.services import EVENT_TYPE_RE

    assert all(EVENT_TYPE_RE.fullmatch(t) for t in PAYLOAD_KEYS)


def test_the_unrestricted_set_is_empty_in_production_and_never_assigned_there() -> None:
    assert payloads.UNRESTRICTED_EVENT_TYPES == frozenset()
    for rel, source in production_sources():
        if rel == "audit/payloads.py":
            continue
        for node in ast.walk(ast.parse(source)):
            name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
            assert name != "UNRESTRICTED_EVENT_TYPES", rel


def test_every_event_the_auth_code_emits_is_listed() -> None:
    root = Path(__file__).resolve().parent.parent / "accounts"
    emitted: set[str] = set()
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "emit"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                emitted.add(str(node.args[0].value))
    assert emitted and emitted <= set(PAYLOAD_KEYS)
    assert {"auth.login_succeeded", "auth.password_changed", "auth.logout"} <= emitted


def test_the_tenant_log_gets_the_same_discipline_through_emit() -> None:
    from accounts.audit_events import emit

    tenant = Tenant.objects.create(name="T", slug="t")
    with tenant_context(tenant), transaction.atomic(), pytest.raises(InvalidAuditEvent):
        emit("auth.login_failed", user=None, payload={**FAILED, "email": "a@b.com"})
    with transaction.atomic(), pytest.raises(InvalidAuditEvent, match="no entry"):
        emit("auth.unlisted", user=None)


def test_record_event_for_tenants_is_unchanged() -> None:
    tenant = Tenant.objects.create(name="T", slug="t2")
    with tenant_context(tenant), transaction.atomic():
        event = record_event(event_type="item.created", actor=None, payload={"any": "shape"})
    assert event.payload == {"any": "shape"}
