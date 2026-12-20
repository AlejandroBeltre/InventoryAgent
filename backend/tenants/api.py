"""Authentication-aware tenant context for DRF views (option C, S2-01).

With JWT authentication Django's own `request.user` is always anonymous (there is no
session), so TenantMiddleware sets no tenant. DRF authenticates inside the view, so the
tenant must be set there: `TenantContextMixin` does it right after authentication, from
the DRF-authenticated user, through the same `get_active_tenant()` resolver the
middleware uses (a database read on every request: nothing about tenant, membership or
role is ever taken from a token).

Guarantees:

* The context is a function of the DRF-authenticated user ONLY. An anonymous caller, or a
  user without an active tenant, runs with NO tenant (never one inherited from outside).
* It is restored in a `finally` (an ExitStack closed around the whole dispatch), also when
  authentication, a permission, the handler or rendering raises. No later request in the
  same thread can see this request's tenant.
* A lazily rendered response is rendered INSIDE the context.
* A view that does not use this mixin never gets a tenant under JWT; the default
  permission (accounts.permissions.TenantRequired) then refuses it with a 403. A test
  requires every routed DRF view to use the mixin.
"""

from __future__ import annotations

from contextlib import ExitStack
from typing import Any

from django.http import HttpRequest, HttpResponseBase
from rest_framework.request import Request
from rest_framework.views import APIView

from .context import tenant_context
from .models import Tenant


class TenantContextMixin:
    _tenant_stack: ExitStack

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        with ExitStack() as stack:
            self._tenant_stack = stack
            response: HttpResponseBase = super().dispatch(request, *args, **kwargs)  # type: ignore[misc]
            if getattr(response, "is_rendered", True) is False:
                response.render()  # type: ignore[attr-defined]
            return response

    def perform_authentication(self, request: Request) -> None:
        super().perform_authentication(request)  # type: ignore[misc]
        user = request.user
        tenant: Tenant | None = None
        if user is not None and user.is_authenticated:
            getter = getattr(user, "get_active_tenant", None)
            if getter is None:
                raise TypeError(
                    "Authenticated user model lacks get_active_tenant(); "
                    "it must implement TenantAwareUser."
                )
            tenant = getter()
        self._tenant_stack.enter_context(tenant_context(tenant))


class TenantAPIView(TenantContextMixin, APIView):
    """Base class for plain DRF views. ViewSets add `TenantContextMixin` first instead."""
