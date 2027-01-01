"""S2-01: option B (tenant-required default permission), option C (DRF tenant hook) and the
explicit allowlist of views a user with no tenant may still call (S1-07 review F5)."""

from __future__ import annotations

from typing import Any

import pytest
from accounts.permissions import HasAction, TenantRequired
from accounts.roles import Action
from accounts.step_up import FreshMfa
from django.test import RequestFactory
from django.urls import reverse
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework.views import APIView
from tenants.api import TenantAPIView, TenantContextMixin
from tenants.context import get_current_tenant_or_none, tenant_context
from tenants.middleware import is_tenant_optional

from tests.auth_helpers import bearer, login
from tests.harness.routes import enumerate_routes
from tests.harness.world import World
from tests.testapp import api as testapi
from tests.testapp.models import Widget

pytestmark = pytest.mark.django_db

ADMIN = "admin-a@example.com"


@pytest.fixture
def api(settings: Any) -> None:
    settings.ROOT_URLCONF = "tests.testapp.api_urls"


def _probe(user_email: str) -> Any:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Test-Token {user_email}")
    return client


# ---- option B: the default permission ---------------------------------------------------------


def test_the_drf_default_permission_is_the_tenant_required_class(settings: Any) -> None:
    assert settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"] == [
        "accounts.permissions.TenantRequired"
    ]
    assert settings.REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"] == [
        "accounts.authentication.JWTAuthentication"
    ]
    assert APIView.permission_classes == [TenantRequired]


def test_a_view_without_permission_classes_refuses_every_caller_but_a_member(
    api: None, world: World
) -> None:
    """Tokenless, tenantless, deactivated and superuser callers: a clean 403 (never a 500)."""
    testapi.TokenWidgetsForgotPermission.ran = 0
    refused = [
        _probe(world.no_membership.email),
        _probe(world.superuser.email),
        _probe(world.inactive_member.email),
        _probe(world.c.users["admin"].email),  # tenant deactivated
    ]
    for client in refused:
        response = client.get("/token-forgot/")
        assert response.status_code == 403
        assert response.json()["code"] == "no_active_tenant"
    assert APIClient().get("/token-forgot/").status_code in (401, 403)
    assert testapi.TokenWidgetsForgotPermission.ran == 0
    assert get_current_tenant_or_none() is None


def test_cross_tenant_caller_is_refused_by_the_default_permission(world: World) -> None:
    """A member of A, with the context pointing at B, is denied (membership != context)."""
    request = RequestFactory().get("/")
    drf_request = Request(request)
    drf_request.user = world.a.users["admin"]
    permission = TenantRequired()
    with tenant_context(world.a.tenant):
        assert permission.has_permission(drf_request, None) is True
    with tenant_context(world.b.tenant):
        assert permission.has_permission(drf_request, None) is False
    assert permission.has_permission(drf_request, None) is False  # no context at all


def test_default_permission_error_has_a_machine_readable_code_and_translation(
    api: None, world: World
) -> None:
    response = _probe(world.no_membership.email).get("/token-forgot/", HTTP_ACCEPT_LANGUAGE="es")
    assert response.json() == {
        "code": "no_active_tenant",
        "detail": "Tu cuenta no tiene ninguna organización activa.",
    }


# ---- option C: the authentication-aware tenant hook ----------------------------------------------


def test_tenant_is_set_from_the_authenticated_user_and_reset_afterwards(
    api: None, world: World
) -> None:
    response = _probe(world.a.users["viewer"].email).get("/tenant-probe/")
    assert response.json() == {"tenant": "a"}
    assert get_current_tenant_or_none() is None
    assert _probe(world.b.users["viewer"].email).get("/tenant-probe/").json() == {"tenant": "b"}


def test_user_without_tenant_runs_with_no_tenant(api: None, world: World) -> None:
    assert _probe(world.no_membership.email).get("/tenant-probe/").json() == {"tenant": None}
    assert _probe(world.c.users["admin"].email).get("/tenant-probe/").json() == {"tenant": None}


def test_anonymous_request_never_inherits_a_tenant(api: None, world: World) -> None:
    class Leak(TenantAPIView):
        permission_classes = [AllowAny]
        authentication_classes: list[Any] = []

        def get(self, request: Request) -> Response:
            tenant = get_current_tenant_or_none()
            return Response({"tenant": tenant.slug if tenant else None})

    view = Leak.as_view()
    with tenant_context(world.a.tenant):  # something outside left a tenant set
        response = view(RequestFactory().get("/x"))
        assert response.data == {"tenant": None}  # the hook cleared it for this request
        assert get_current_tenant_or_none() == world.a.tenant  # and restored it afterwards


def test_tenant_comes_from_the_drf_user_not_from_the_django_session_user(
    api: None, world: World
) -> None:
    """Mixed authentication: a session for A plus a bearer token for B runs as B in B."""
    client = _probe(world.b.users["viewer"].email)
    client.force_login(world.a.users["viewer"])
    assert client.get("/tenant-probe/").json() == {"tenant": "b"}
    assert get_current_tenant_or_none() is None


def test_context_is_reset_after_an_exception_in_the_view(api: None, world: World) -> None:
    client = APIClient(raise_request_exception=False)
    client.credentials(HTTP_AUTHORIZATION=f"Test-Token {world.a.users['viewer'].email}")
    assert client.get("/tenant-probe/?boom=1").status_code == 500
    assert get_current_tenant_or_none() is None
    # No later request sees a stale tenant: a tenantless user right after reports none.
    assert _probe(world.no_membership.email).get("/tenant-probe/").json() == {"tenant": None}


def test_context_is_reset_after_a_permission_denial_and_a_bad_token(
    api: None, world: World
) -> None:
    assert _probe(world.no_membership.email).get("/token-forgot/").status_code == 403
    assert get_current_tenant_or_none() is None
    assert bearer("not-a-token").get("/widgets/").status_code == 401
    assert get_current_tenant_or_none() is None


def test_context_is_reset_when_authentication_succeeds_but_a_later_step_raises(
    world: World,
) -> None:
    class Boom(TenantAPIView):
        authentication_classes = [testapi.TokenHeaderAuthentication]
        permission_classes = [IsAuthenticated]

        def get(self, request: Request) -> Response:
            assert get_current_tenant_or_none() == world.a.tenant
            raise RuntimeError("handler failed")

    request = RequestFactory().get("/x", HTTP_AUTHORIZATION=f"Test-Token {ADMIN}")
    with pytest.raises(RuntimeError, match="handler failed"):
        Boom.as_view()(request)
    assert get_current_tenant_or_none() is None


def test_a_lazily_rendered_response_is_rendered_inside_the_context(world: World) -> None:
    with tenant_context(world.a.tenant):
        Widget.objects.create(name="lazy-row")

    class Lazy(TenantAPIView):
        authentication_classes = [testapi.TokenHeaderAuthentication]
        permission_classes = [IsAuthenticated]

        def get(self, request: Request) -> Response:
            # A lazy queryset: DRF's encoder evaluates it at RENDER time, which must still be
            # inside the tenant context (otherwise TenantContextMissing).
            return Response({"rows": Widget.objects.values("name")})

    request = RequestFactory().get("/x", HTTP_AUTHORIZATION=f"Test-Token {ADMIN}")
    response = Lazy.as_view()(request)
    assert response.is_rendered and b"lazy-row" in response.content
    assert get_current_tenant_or_none() is None


def test_every_routed_drf_view_uses_the_tenant_mixin_and_a_pinned_permission() -> None:
    """The hook is opt-in per class, so the real URL conf may not contain a DRF view without it,
    and only the views named here may opt out of the default permission."""
    expected = {
        "accounts:login": AllowAny,
        "accounts:token-refresh": AllowAny,
        "accounts:password-reset": AllowAny,
        "accounts:password-reset-confirm": AllowAny,
        "accounts:logout": IsAuthenticated,
        "accounts:me": IsAuthenticated,
        "accounts:password-change": IsAuthenticated,
        # S2-02: the MFA views. verify is public (challenge in the body); the rest need a
        # tenant (the default permission) and the regenerate view adds the step-up check.
        "accounts:mfa-verify": AllowAny,
        "accounts:mfa-enroll-begin": TenantRequired,
        "accounts:mfa-enroll-confirm": TenantRequired,
        "accounts:mfa-status": TenantRequired,
        "accounts:mfa-step-up": TenantRequired,
        "accounts:mfa-disable": TenantRequired,
        "accounts:mfa-replace-confirm": TenantRequired,
        # S2-25: the OpenAPI schema (also gated by API_SCHEMA_ENABLED).
        "api-schema": TenantRequired,
        # The Swagger UI page: a public static shell (same gate); the schema it loads is not public.
        "api-docs": AllowAny,
    }
    seen: dict[str, Any] = {}
    for route in enumerate_routes("config.urls"):
        view_class = getattr(route.callback, "cls", None)
        if view_class is None:
            continue  # a plain Django view (health): not part of the DRF API
        assert issubclass(view_class, TenantContextMixin), f"{route.name} lacks the tenant hook"
        assert route.name is not None
        if route.name.startswith(
            (
                "catalog:",
                "policies:",
                "history:",
                "imports:",
                "forecasts:",
                "proposals:",
                "alerts:",
            )
        ):
            # S2-03: these views opt out of nothing. They name their permission (VIEW, and
            # EDIT_DATA for unsafe methods through get_permissions) and are pinned one by one in
            # tests/test_catalog_api.py::test_every_catalog_route_needs_a_role_permission (the
            # import views in tests/test_import_api.py, the forecast and alert views in
            # tests/test_forecast_runs.py, the proposal views in tests/test_proposals.py).
            assert not set(view_class.permission_classes) & {AllowAny, IsAuthenticated}
            continue
        seen[route.name] = view_class.permission_classes
    for name in ("accounts:mfa-recovery-regenerate", "accounts:mfa-replace-begin"):
        assert seen.pop(name) == [TenantRequired, FreshMfa]
    # S2-26: administrator actions on a member (a role permission, which also needs a tenant).
    for name in ("members:mfa-enrolment-link", "members:mfa-reset"):
        permission, step_up = seen.pop(name)
        assert step_up is FreshMfa
        assert issubclass(permission, HasAction) and permission.action is Action.MANAGE_USERS
    # S2-30: the member list, administrators only.
    (permission,) = seen.pop("members:member-list")
    assert issubclass(permission, HasAction) and permission.action is Action.MANAGE_USERS
    # S6-05: the audit log export, administrators only.
    (permission,) = seen.pop("audit:export")
    assert issubclass(permission, HasAction) and permission.action is Action.VIEW_AUDIT_LOG
    assert {k: v for k, v in seen.items()} == {k: [v] for k, v in expected.items()}


def test_tenant_optional_views_setting_matches_the_views_that_opt_out(settings: Any) -> None:
    tenantless_ok = {
        name for name, perms in _routed_permissions().items() if perms == [IsAuthenticated]
    }
    assert set(settings.TENANT_OPTIONAL_VIEWS) == tenantless_ok


def _routed_permissions() -> dict[str, Any]:
    return {
        r.name: r.callback.cls.permission_classes
        for r in enumerate_routes("config.urls")
        if r.name and hasattr(r.callback, "cls")
    }


# ---- the tenantless allowlist (S1-07 review F5) -------------------------------------------------


def test_tenantless_user_reaches_exactly_three_authenticated_views(world: World) -> None:
    client = bearer(login(world.no_membership.email).json()["access_token"])
    reachable = []
    for route in enumerate_routes("config.urls"):
        view_class = getattr(route.callback, "cls", None)
        if view_class is None or view_class.permission_classes != [IsAuthenticated]:
            continue
        status = client.get(reverse(route.name or "")).status_code
        status = status if status != 405 else client.post(reverse(route.name or "")).status_code
        assert status != 403, route.name
        reachable.append(route.name)
    assert sorted(str(r) for r in reachable) == [
        "accounts:logout",
        "accounts:me",
        "accounts:password-change",
    ]


def test_a_default_permission_view_is_denied_to_a_tenantless_user(api: None, world: World) -> None:
    client = World.client_for(world.no_membership)
    for url in ("/widgets/", "/token-forgot/"):
        assert client.get(url).status_code == 403


def test_middleware_allowlist_is_exact_names_pinned_to_their_code(
    settings: Any, world: World
) -> None:
    factory = RequestFactory()
    assert is_tenant_optional(factory.get("/api/auth/me/"))
    assert is_tenant_optional(factory.post("/api/auth/token/logout/"))
    assert is_tenant_optional(factory.post("/api/auth/password/change/"))
    for path in (
        "/api/auth/login/",
        "/api/auth/me",  # not a route
        "/api/auth/me/extra/",
        "/api/auth/token/refresh/",
        "/health",
        "/nowhere/",
    ):
        assert not is_tenant_optional(factory.get(path)), path
    # A name pinned to a different class is not optional (a swapped view is not waved through).
    settings.TENANT_OPTIONAL_VIEWS = {"accounts:me": "accounts.views.PasswordChangeView"}
    assert not is_tenant_optional(factory.get("/api/auth/me/"))


def test_middleware_lets_a_session_user_with_no_tenant_reach_only_the_allowlist(
    world: World,
) -> None:
    """The Django-session path (not used by the API, kept safe): 403 everywhere else."""
    client = World.session_client_for(world.no_membership)
    for path in ("/api/auth/me/", "/api/auth/token/logout/", "/api/auth/password/change/"):
        response = client.get(path)
        assert response.json().get("code") != "no_membership", path  # the middleware let it pass
    for path in ("/api/auth/login/", "/api/auth/token/refresh/", "/health"):
        response = client.get(path)
        assert response.status_code == 403 and response.json()["code"] == "no_membership", path
