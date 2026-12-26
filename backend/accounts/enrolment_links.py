"""One-time MFA enrolment links (S2-26, owner decision 2026-12-23; S2-02 review F3 and F4).

Whoever knows a password must not be able to bind their own authenticator to the account. So a
first enrolment that POLICY requires (accounts.mfa.policy_for: the approver role, the tenant
setting, or an administrator's reset) needs a second proof besides the password: a link that an
administrator of the user's tenant issued and handed over in person or over a channel they trust.

* The link carries 256 random bits in the URL FRAGMENT, which a browser never sends to a server.
  Only a SHA-256 hash is stored (nothing to brute force at that size). The link itself is shown
  once, to the administrator, and appears in no log or audit payload.
* It works for one user, in the tenant that issued it, for one completed enrolment, until it
  expires (settings.MFA_ENROLMENT_LINK_SECONDS). Issuing a new link ends the previous one.
* The link alone opens nothing: the user still signs in with their password first.
* `begin_enrolment` ties the pending secret to the link and `confirm_enrolment` spends it, so a
  pending secret created without a link can never be confirmed once a link is needed.

Every function here runs inside the caller's `transaction.atomic()` with the USER ROW LOCKED
(accounts.locking), which serialises all writes to a user's links; no link row lock is needed.
They enter the user's own active tenant themselves, so a link issued by a tenant the user has
since left can never be found.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone
from tenants.context import tenant_context

from .audit_events import emit
from .models import MfaEnrolmentLink, User

_TOKEN_BYTES = 32


@dataclass(frozen=True)
class IssuedLink:
    """A new link. `url` is a credential: return it once to the issuer, never store or log it."""

    url: str
    expires_at: datetime

    def __repr__(self) -> str:  # a traceback or log line must not show the link
        return f"IssuedLink(expires_at={self.expires_at.isoformat()})"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(user: User, *, actor: User | None) -> IssuedLink:
    """Create the user's only live link. `actor` is the administrator (None: the operator)."""
    tenant = user.get_active_tenant()
    if tenant is None:
        raise ValueError("an enrolment link needs a user with an active tenant")
    now = timezone.now()
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    expires = now + timedelta(seconds=int(settings.MFA_ENROLMENT_LINK_SECONDS))
    revoke_live(user, now)
    with tenant_context(tenant):
        MfaEnrolmentLink.objects.create(
            user=user, token_hash=_hash(token), created_at=now, expires_at=expires
        )
    emit("mfa.enrolment_link_issued", user=user, actor=actor)
    return IssuedLink(settings.MFA_ENROLMENT_URL_TEMPLATE.format(token=token), expires)


def find_live(user: User, token: str) -> int | None:
    """The id of the user's live link with this token, or None (unknown, used, replaced,
    expired and another user's link all look the same)."""
    tenant = user.get_active_tenant()
    if tenant is None:
        return None
    with tenant_context(tenant):
        found: int | None = (
            MfaEnrolmentLink.objects.live(timezone.now())
            .filter(user_id=user.pk, token_hash=_hash(token))
            .values_list("pk", flat=True)
            .first()
        )
    return found


def spend(user: User, link_id: int) -> bool:
    """Use the link up. False when it is no longer live (spent, replaced or expired)."""
    tenant = user.get_active_tenant()
    if tenant is None:
        return False
    now = timezone.now()
    with tenant_context(tenant):
        won: int = (
            MfaEnrolmentLink.objects.live(now)
            .filter(pk=link_id, user_id=user.pk)
            .update(used_at=now)
        )
    return won == 1


def revoke_live(user: User, now: datetime | None = None) -> None:
    """End every unused link of the user (a new one replaces it, or enrolment is complete)."""
    tenant = user.get_active_tenant()
    if tenant is None:
        return
    with tenant_context(tenant):
        MfaEnrolmentLink.objects.filter(
            user_id=user.pk, used_at__isnull=True, revoked_at__isnull=True
        ).update(revoked_at=now or timezone.now())
