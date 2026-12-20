from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import Resolver404, resolve
from django.utils.translation import gettext

from .context import tenant_context
from .models import Tenant


class TenantAwareUser(Protocol):
    """Contract the custom user model (S1-07) must satisfy."""

    is_authenticated: bool

    def get_active_tenant(self) -> Tenant | None: ...

    def get_tenant_denial_reason(self) -> str | None: ...


def view_target(callback: Callable[..., object]) -> str:
    """Dotted name of the class (DRF, class-based) or function behind a URL callback."""
    target = getattr(callback, "cls", None) or getattr(callback, "view_class", None)
    if target is None:
        target = getattr(callback, "__wrapped__", callback)
    return f"{getattr(target, '__module__', '?')}.{getattr(target, '__qualname__', '?')}"


def is_tenant_optional(request: HttpRequest) -> bool:
    """True only for a view named in settings.TENANT_OPTIONAL_VIEWS AND whose code is the
    pinned one (S1-07 review F5). Exact view names, never path prefixes; an unknown or
    unresolvable path is not optional."""
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    pinned = settings.TENANT_OPTIONAL_VIEWS.get(match.view_name)
    return pinned is not None and pinned == view_target(match.func)


class TenantMiddleware:
    """Set the current tenant from `request.user.get_active_tenant()`.

    Anonymous users run with no tenant set: any tenant-owned query then raises
    TenantContextMissing. An authenticated user with no active tenant (no or
    inactive membership, or a deactivated tenant) gets a 403 and the view never
    runs, except for the explicit allowlist settings.TENANT_OPTIONAL_VIEWS (log out,
    change password, who am I), which run with no tenant set. The context is always
    restored after the response, including on exceptions. Must come after
    AuthenticationMiddleware.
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
            if tenant is None and not is_tenant_optional(request):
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
