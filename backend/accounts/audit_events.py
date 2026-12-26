"""Audit events for authentication (rule 5), routed to the right log.

* Every event type must be listed in audit.payloads with its exact payload keys; `emit`
  refuses anything else before writing (the tenant log gets the same discipline as the
  platform log).
* Sign-in, sign-out and token-reuse events go to the TENANT log (`record_event`) when the
  user has an active tenant, so tenant admins can see them; otherwise to the PLATFORM log.
  Password events always go to the platform log: the account is not tenant-owned (S2-17).
* `user` is the account the event is about (stored as the event target, never as an email);
  `actor` is who performed it (None when nobody is authenticated yet). Failed logins for an
  unknown email have `user=None`: no email, no hash, nothing identifying is stored.
* Call inside the `transaction.atomic()` of the change the event describes. A failed
  attempt has nothing to roll back, so the caller wraps just the event in its own atomic
  block and then RETURNS a response; raising an exception afterwards could roll the event
  back if ATOMIC_REQUESTS were ever enabled (a test pins that it is not).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from audit import payloads
from audit.services import record_event, record_platform_event
from tenants.context import tenant_context

from .models import User

TENANT_ROUTED = frozenset(
    {
        "auth.login_succeeded",
        "auth.login_failed",
        "auth.account_locked",
        "auth.logout",
        "auth.refresh_reuse_detected",
        # S2-02: every MFA event about a user with an active tenant is visible to that tenant.
        "mfa.challenge_issued",
        "mfa.enroll_started",
        "mfa.enroll_confirmed",
        "mfa.enroll_failed",
        "mfa.verify_succeeded",
        "mfa.verify_failed",
        "mfa.recovery_code_used",
        "mfa.recovery_codes_regenerated",
        "mfa.disabled",
        "mfa.enrolment_link_issued",  # S2-26
        "mfa.replace_started",
        "mfa.replaced",
        "mfa.replace_failed",
        "mfa.admin_reset",
        "mfa.admin_action_refused",
        "mfa.step_up_succeeded",
        "mfa.step_up_failed",
    }
)


def emit(
    event_type: str,
    *,
    user: User | None,
    actor: User | None = None,
    payload: Mapping[str, Any] | None = None,
) -> None:
    data = dict(payload or {})
    payloads.enforce(event_type, data)
    tenant = user.get_active_tenant() if user is not None and event_type in TENANT_ROUTED else None
    if tenant is not None:
        with tenant_context(tenant):
            record_event(event_type=event_type, actor=actor, target=user, payload=data)
    else:
        record_platform_event(event_type=event_type, actor=actor, target=user, payload=data)
