from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils.translation import gettext

from .context import tenant_context
from .models import Tenant


class TenantAwareUser(Protocol):
    """Contract the custom user model (S1-07) must satisfy."""

    is_authenticated: bool

    def get_active_tenant(self) -> Tenant | None: ...

    def get_tenant_denial_reason(self) -> str | None: ...


class TenantMiddleware:
    """Set the current tenant from `request.user.get_active_tenant()`.

    Anonymous users run with no tenant set: any tenant-owned query then raises
    TenantContextMissing. An authenticated user with no active tenant (no or
    inactive membership, or a deactivated tenant) gets a 403 and the view never
    runs. The context is always restored after the response, including on
    exceptions. Must come after AuthenticationMiddleware.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        tenant: Tenant | None = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            getter = getattr(user, "get_active_tenant", None)
            if getter is None:
                raise TypeError(
                    "Authenticated user model lacks get_active_tenant(); "
                    "it must implement TenantAwareUser."
                )
            tenant = getter()
            if tenant is None:
                return self._deny(user)
        with tenant_context(tenant):
            return self.get_response(request)

    @staticmethod
    def _deny(user: TenantAwareUser) -> HttpResponse:
        reason = user.get_tenant_denial_reason() or "no_active_tenant"
        return JsonResponse(
            {
                "code": reason,
                "detail": gettext("Your account has no active organisation."),
            },
            status=403,
        )
