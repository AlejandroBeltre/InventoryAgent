"""Shared helpers for the S2-02 MFA tests."""

from __future__ import annotations

from typing import Any

from accounts import enrolment_links, mfa_crypto, totp
from accounts.models import MfaCredential, User
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIClient

from tests.auth_helpers import bearer, login


def enable_mfa(user: User, *, confirmed: bool = True) -> str:
    """Give `user` an MFA credential directly (test setup). Returns the base32 secret."""
    secret = totp.generate_secret()
    key_id, sealed = mfa_crypto.seal(secret, user.pk)
    now = timezone.now()
    MfaCredential.objects.create(
        user=user,
        key_id=key_id,
        secret_encrypted=sealed,
        created_at=now,
        confirmed_at=now if confirmed else None,
    )
    return secret


def code_for(secret: str, offset_seconds: float = 0.0) -> str:
    return totp.totp_at(secret, timezone.now().timestamp() + offset_seconds)


def mfa_post(client: APIClient, name: str, data: dict[str, Any] | None = None, **extra: Any) -> Any:
    response = client.post(reverse(f"accounts:{name}"), data or {}, format="json", **extra)
    assert isinstance(response, Response)
    return response


def verify(challenge: str, code: str, client: APIClient | None = None) -> Any:
    return mfa_post(client or APIClient(), "mfa-verify", {"challenge": challenge, "code": code})


def login_with_mfa(email: str, password: str, secret: str) -> Any:
    """Password step, then the TOTP step. Returns the verify response."""
    first = login(email, password)
    assert first.status_code == 401 and first.json()["code"] == "mfa_required", first.json()
    return verify(first.json()["challenge"], code_for(secret))


def authed(email: str, password: str, secret: str) -> tuple[APIClient, Any]:
    """A client holding a fresh access token (full MFA login)."""
    response = login_with_mfa(email, password, secret)
    assert response.status_code == 200, response.json()
    return bearer(response.json()["access_token"]), response


def link_token(user: User) -> str:
    """The token of a new enrolment link for `user`, issued directly (test setup)."""
    with transaction.atomic():
        url = enrolment_links.issue(user, actor=None).url
    return url.split("#token=")[1]


def begin_with_link(client: APIClient, user: User) -> Any:
    """Start the enrolment policy requires: the enrolment challenge plus an administrator's link."""
    return mfa_post(client, "mfa-enroll-begin", {"enrolment_link": link_token(user)})
