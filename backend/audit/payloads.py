"""The per-event-type payload allowlist for the platform audit log (S2-01).

Required by the S2-17 security review as a hard gate for the first caller of
`record_platform_event`: the platform log is irreversible (the application role cannot
delete, backups keep everything), so a payload may only carry fields that were reviewed
in advance. `record_platform_event` calls `enforce` and refuses, loudly:

* an event type that is not listed here,
* a payload whose keys are not EXACTLY the listed keys (an extra key, or a missing one),
* a payload value that is not a plain scalar (str, int, bool) or None.

Rules for adding an entry (security review required):

* keys name ids, counts, booleans or short fixed vocabularies, never free text;
* never a password, token, key, email address, name or any request-supplied string.
  Who an event is about goes in the event's `target` (a saved model instance), not in
  the payload; who did it goes in `actor`;
* values are built server-side. Never put a request body or a model snapshot in a payload.

Events about a user's tenant activity are written with `record_event` when the user has an
active tenant (see accounts.audit_events), and with `record_platform_event` otherwise. The
same table governs both, so a type means the same thing in either log.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from typing import Any

from .exceptions import InvalidAuditEvent

PAYLOAD_KEYS: dict[str, frozenset[str]] = {
    # Created by the create_user management command (a platform operator action).
    "user.created": frozenset({"user_id"}),
    # Created by the generate_demo_data management command (S2-10). The target is the tenant.
    "tenant.created": frozenset(),
    # Sign-in. `reason` is one of: invalid_credentials, user_inactive.
    "auth.login_succeeded": frozenset(),
    # S2-27 (review F4): ONE event per account, reason, client network and window, written
    # once the window has ended (accounts.login_failures). `count`: occurrences in the window.
    # `reason`: invalid_credentials | user_inactive (failed logins), or, for an email that
    # matches no account only, locked_account_ip | locked_account (locks put on; review F1).
    # `ip_prefix`: the client network truncated to /24 (IPv4) or /48 (IPv6), or "unknown";
    # never a full address (built by accounts.login_failures.ip_prefix, never a request
    # string). `first_failed_at` / `last_failed_at`: ISO 8601 UTC times, server clock.
    "auth.login_failed": frozenset(
        {"reason", "count", "ip_prefix", "first_failed_at", "last_failed_at"}
    ),
    # `scope`: account_ip (locked for one client network) | account (account-wide ceiling).
    "auth.account_locked": frozenset({"lockout_seconds", "scope"}),
    "auth.logout": frozenset({"all_devices"}),
    # A rotated or revoked refresh token was presented again; its family was revoked.
    "auth.refresh_reuse_detected": frozenset(),
    "auth.password_changed": frozenset(),
    "auth.password_change_failed": frozenset(),
    "auth.password_reset_requested": frozenset(),
    "auth.password_reset_ignored": frozenset({"reason"}),
    "auth.password_reset_email_failed": frozenset(),
    "auth.password_reset_completed": frozenset(),
    "auth.password_reset_rejected": frozenset({"reason"}),
    # S2-02 MFA. Fixed vocabularies and counts only: never a secret, code or hash.
    # `purpose`: verify | enroll. `method`: totp | recovery. `reason`: invalid_code |
    # code_reused | invalid_password | invalid_link | link_required. `codes_issued` /
    # `remaining` / `count`: integers.
    "mfa.challenge_issued": frozenset({"purpose"}),
    "mfa.enroll_started": frozenset(),
    # `with_link` (S2-26): an administrator's one-time link was used.
    "mfa.enroll_confirmed": frozenset({"codes_issued", "with_link"}),
    "mfa.enroll_failed": frozenset({"reason"}),
    "mfa.verify_succeeded": frozenset({"method"}),
    "mfa.verify_failed": frozenset({"reason"}),
    "mfa.recovery_code_used": frozenset({"remaining"}),
    "mfa.recovery_codes_regenerated": frozenset({"codes_issued"}),
    "mfa.disabled": frozenset(),
    "mfa.step_up_succeeded": frozenset({"method"}),
    "mfa.step_up_failed": frozenset({"reason"}),
    # S2-26. The target is the user concerned; the actor is the administrator (None: the platform
    # operator's command) for the link and the reset. The link itself is never recorded.
    "mfa.enrolment_link_issued": frozenset(),
    "mfa.replace_started": frozenset(),
    "mfa.replaced": frozenset({"codes_issued"}),
    "mfa.replace_failed": frozenset({"reason"}),
    # `reason`: requested | role_granted (a self-made setup, removed when its owner becomes an
    # approver or administrator).
    "mfa.admin_reset": frozenset({"reason"}),
    # An administrator gave a wrong password for a link or a reset; the target is the admin.
    "mfa.admin_action_refused": frozenset({"reason"}),
    "mfa.secrets_reencrypted": frozenset({"count"}),
    # S4-03: the scheduled fetch of public exchange rates. `currency`: a code of
    # tenants.models.RateCurrency. `added` / `corrected`: rows. `reason`: a code of
    # exchange_rates.ecb (http_<status> | no_connection | too_large | too_slow | incomplete |
    # unexpected_answer | empty), never text from the server.
    "exchange_rates.fetched": frozenset({"currency", "added", "corrected"}),
    "exchange_rates.fetch_failed": frozenset({"currency", "reason"}),
}

# Event types exempt from the allowlist. EMPTY in production, always. It exists only so the
# mechanics tests of the log itself (secret tripwire, size caps) can use throwaway types;
# they patch it inside the test. A test pins that it is empty here and that no production
# module assigns it.
UNRESTRICTED_EVENT_TYPES: frozenset[str] = frozenset()

_SCALARS = (str, int, bool)


def _is_ip_prefix(value: Any) -> bool:
    """S2-27 review F4: `ip_prefix` is "unknown", an IPv4 /24 or an IPv6 /48 network in its
    canonical form (host bits zero), never an address. Checked at write time, whoever writes."""
    if value == "unknown":
        return True
    if not isinstance(value, str):
        return False
    try:
        network = ipaddress.ip_network(value, strict=True)
    except ValueError:
        return False
    wanted = 24 if network.version == 4 else 48
    return network.prefixlen == wanted and str(network) == value


# Keys whose VALUE is constrained too, in every event type that lists them.
VALUE_RULES = {"ip_prefix": _is_ip_prefix}


def expected_keys(event_type: str) -> frozenset[str]:
    keys = PAYLOAD_KEYS.get(event_type)
    if keys is None:
        raise InvalidAuditEvent(f"event_type {event_type!r} has no entry in the payload allowlist.")
    return keys


def enforce(event_type: str, payload: Mapping[str, Any]) -> None:
    """Raise InvalidAuditEvent unless `payload` is exactly what `event_type` allows."""
    if event_type in UNRESTRICTED_EVENT_TYPES:
        return
    keys = expected_keys(event_type)
    actual = set(payload)
    if actual != keys:
        extra, missing = sorted(actual - keys), sorted(keys - actual)
        raise InvalidAuditEvent(
            f"payload keys for {event_type!r} must be exactly {sorted(keys)}; "
            f"unexpected={extra} missing={missing}."
        )
    for key, value in payload.items():
        if value is not None and not isinstance(value, _SCALARS):
            raise InvalidAuditEvent(f"payload value for {key!r} must be a plain scalar.")
        rule = VALUE_RULES.get(key)
        if rule is not None and not rule(value):
            raise InvalidAuditEvent(f"payload value for {key!r} has the wrong form.")
