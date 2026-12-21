"""The reusable step-up check (S2-02, FR-F5): "this login proved MFA within the last N minutes".

Two forms, one rule (`ensure_step_up`):

* a DRF permission class: `permission_classes = [TenantRequired, step_up_permission(10)]`
  (or `FreshMfa`, the default window);
* a decorator for a view method: `@step_up_required(max_age_minutes=5)` above `def post(...)`.

The rule fails closed. It needs an access token (a DRF-authenticated request whose `auth` is the
verified access-token claims), an MFA credential that is enabled NOW, and an `mfa_verified_at`
stamp on this login family (login with MFA, or POST /api/auth/mfa/step-up/) that is no older
than the window and not in the future. A user without MFA enabled can never satisfy it. A
refusal is `403 {"code": "step_up_required", "detail": ..., "max_age_minutes": N}`: the client
calls the step-up endpoint and retries. The window defaults to
`settings.MFA_STEP_UP_MAX_AGE_MINUTES`.

The approval endpoints (S5-03) apply it. It never changes data by itself.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, TypeVar, cast

from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.exceptions import NotAuthenticated
from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from . import jwt, mfa, tokens
from .errors import AuthApiError
from .models import User

F = TypeVar("F", bound=Callable[..., Any])


MAX_WINDOW_MINUTES = 60  # "fresh" must never quietly come to mean "today" (review F5)


def _checked_window(max_age_minutes: float | None) -> float | None:
    if max_age_minutes is not None and (
        isinstance(max_age_minutes, bool) or not 0 < max_age_minutes <= MAX_WINDOW_MINUTES
    ):
        raise ValueError(
            f"max_age_minutes must be a positive number of at most {MAX_WINDOW_MINUTES} or None"
        )
    return max_age_minutes


def ensure_step_up(request: Request, max_age_minutes: float | None = None) -> None:
    """Raise unless the request's login proved MFA recently. Authentication errors stay 401."""
    user = request.user
    claims = request.auth
    if not isinstance(user, User) or not user.is_authenticated:
        raise NotAuthenticated()
    window = mfa.default_window_minutes() if max_age_minutes is None else max_age_minutes
    fresh = (
        isinstance(claims, jwt.Claims)
        and claims.type == tokens.ACCESS
        and mfa.has_fresh_mfa(user, claims.jti, window)
    )
    if not fresh:
        raise AuthApiError(
            "step_up_required",
            _("Confirm your identity with a verification code to continue."),
            status_code=status.HTTP_403_FORBIDDEN,
            extra={"max_age_minutes": window},
        )


def step_up_permission(max_age_minutes: float | None = None) -> type[BasePermission]:
    """A permission class that applies `ensure_step_up` with the given window."""
    window = _checked_window(max_age_minutes)

    class StepUpPermission(BasePermission):
        def has_permission(self, request: Request, view: Any) -> bool:
            ensure_step_up(request, window)
            return True

    return StepUpPermission


FreshMfa = step_up_permission()


def step_up_required(max_age_minutes: float | None = None) -> Callable[[F], F]:
    """Decorator for a DRF view method `def post(self, request, ...)`.

    Runs after DRF authentication and permission checks (it wraps the handler), so the caller
    is already authenticated and in a tenant when it applies.
    """
    window = _checked_window(max_age_minutes)

    def decorate(handler: F) -> F:
        @functools.wraps(handler)
        def wrapper(self: Any, request: Request, *args: Any, **kwargs: Any) -> Any:
            ensure_step_up(request, window)
            return handler(self, request, *args, **kwargs)

        return cast(F, wrapper)

    return decorate
