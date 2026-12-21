"""Shared helpers for the S2-01 authentication tests."""

from __future__ import annotations

from typing import Any

from accounts.models import User
from audit.models import AuditEvent, PlatformAuditEvent
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import PASSWORD

REFRESH_HEADER = {"HTTP_X_AUTH_REFRESH": "1"}


def post(client: APIClient, name: str, data: dict[str, Any] | None = None, **extra: Any) -> Any:
    response = client.post(reverse(f"accounts:{name}"), data or {}, format="json", **extra)
    assert isinstance(response, Response)
    return response


def login(
    email: str, password: str = PASSWORD, client: APIClient | None = None, **extra: Any
) -> Any:
    return post(client or APIClient(), "login", {"email": email, "password": password}, **extra)


def bearer(access: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    return client


def refresh_cookie(response: Any) -> str:
    return str(response.cookies["refresh_token"].value)


def refresh(refresh_token: str, **extra: Any) -> Any:
    client = APIClient()
    client.cookies["refresh_token"] = refresh_token
    return client.post(reverse("accounts:token-refresh"), **{**REFRESH_HEADER, **extra})


def platform_events(event_type: str) -> list[PlatformAuditEvent]:
    operator = User.objects.filter(email="operator-reader@example.com").first()
    if operator is None:
        operator = User.objects.create_user("operator-reader@example.com", "pw-for-tests-only")
    return list(
        PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).filter(
            event_type=event_type
        )
    )


def tenant_events(tenant: Tenant, event_type: str) -> list[AuditEvent]:
    with tenant_context(tenant):
        return list(AuditEvent.objects.filter(event_type=event_type))
