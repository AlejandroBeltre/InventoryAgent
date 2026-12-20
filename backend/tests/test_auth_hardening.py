"""S1-06 follow-ups from the S1-05 / S1-07 reviews: F5 (non-session auth), F6 (role bypass)."""

from __future__ import annotations

import ast
from typing import Any

import pytest
from rest_framework.test import APIClient
from tenants.context import get_current_tenant_or_none
from tenants.exceptions import TenantContextMissing

from tests.harness.world import World
from tests.testapp import api as testapi
from tests.testapp.models import Widget

pytestmark = pytest.mark.django_db


@pytest.fixture
def api(settings: Any) -> None:
    settings.ROOT_URLCONF = "tests.testapp.api_urls"


def _token_client(email: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Test-Token {email}")
    return client


# ---- F5: non-session authentication ---------------------------------------------


def test_token_auth_with_role_permission_is_denied_403_and_view_never_runs(
    api: None, world: World
) -> None:
    from tenants.context import tenant_context

    with tenant_context(world.b.tenant):
        Widget.objects.create(name="b-secret")
    testapi.TokenWidgetsGuarded.ran = 0
    for side in (world.a, world.b):
        client = _token_client(side.users["admin"].email)
        response = client.get("/token-guarded/")
        assert response.status_code == 403
        assert b"b-secret" not in response.content
    assert testapi.TokenWidgetsGuarded.ran == 0
    assert get_current_tenant_or_none() is None


def test_token_auth_without_role_permission_never_reaches_tenant_data(
    api: None, world: World
) -> None:
    """IsAuthenticated alone lets the view run, but with no tenant set. The scoped
    manager then raises TenantContextMissing: loud, and no row is ever returned."""
    from tenants.context import tenant_context

    for side in (world.a, world.b):
        with tenant_context(side.tenant):
            Widget.objects.create(name=f"secret-{side.tenant.slug}")
    client = _token_client(world.a.users["admin"].email)
    with pytest.raises(TenantContextMissing):
        client.get("/token-bare/")
    assert get_current_tenant_or_none() is None


def test_session_request_in_same_view_set_gets_its_own_tenant(api: None, world: World) -> None:
    """Contrast: the session path sets the tenant and returns only that tenant's rows."""
    from tenants.context import tenant_context

    for side in (world.a, world.b):
        with tenant_context(side.tenant):
            Widget.objects.create(name=f"secret-{side.tenant.slug}")
    response = World.client_for(world.a.users["viewer"]).get("/widgets/")
    assert response.status_code == 200
    assert b"secret-a" in response.content and b"secret-b" not in response.content


# ---- F6: no superuser role bypass ---------------------------------------------------


def test_superuser_without_membership_gets_403(api: None, world: World) -> None:
    client = World.client_for(world.superuser)
    # The middleware refuses every authenticated user with no active tenant, even a
    # superuser, before any view or permission class runs.
    for method, url in (("get", "/widgets/"), ("post", "/widgets/"), ("get", "/public/")):
        assert getattr(client, method)(url).status_code == 403, f"{method} {url}"
    assert client.delete("/widgets/1/").status_code == 403


def test_superuser_member_gets_only_the_role_permissions(api: None, world: World) -> None:
    """A superuser who is a viewer in tenant A can read A but not write, and not reach B."""
    from accounts.models import Membership, User
    from tenants.context import tenant_context

    user = User.objects.create_superuser("su-viewer@example.com", "pw")
    Membership.objects.create(user=user, tenant=world.a.tenant, role="viewer")
    with tenant_context(world.b.tenant):
        b_widget = Widget.objects.create(name="b-only")
    client = World.client_for(user)
    assert client.get("/widgets/").status_code == 200
    assert client.post("/widgets/", {"name": "x"}, format="json").status_code == 403
    assert client.get(f"/widgets/{b_widget.pk}/").status_code == 404
    assert client.delete(f"/widgets/{b_widget.pk}/").status_code in (403, 404)


BANNED_PERMISSION_CLASSES = {
    "IsAdminUser",
    "DjangoModelPermissions",
    "DjangoModelPermissionsOrAnonReadOnly",
    "DjangoObjectPermissions",
}
BANNED_PERMISSION_METHODS = {"has_perm", "has_perms", "has_module_perms"}


def role_bypass_offenders(source: str, rel: str) -> list[str]:
    """Use of Django's permission machinery, which grants superusers a bypass of roles."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id in BANNED_PERMISSION_CLASSES:
            found.append(f"{rel}:{node.lineno} {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in (
            BANNED_PERMISSION_CLASSES | BANNED_PERMISSION_METHODS
        ):
            found.append(f"{rel}:{node.lineno} .{node.attr}")
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in BANNED_PERMISSION_CLASSES:
                    found.append(f"{rel}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # Dotted paths in settings, e.g. "rest_framework.permissions.IsAdminUser".
            if node.value.rsplit(".", 1)[-1] in BANNED_PERMISSION_CLASSES:
                found.append(f"{rel}:{node.lineno} '{node.value}'")
        elif isinstance(node, ast.FunctionDef) and node.name in BANNED_PERMISSION_METHODS:
            found.append(f"{rel}:{node.lineno} def {node.name}")
    return found


def test_no_role_bypassing_permission_machinery_in_production_code() -> None:
    from tests.harness.sources import production_sources

    offenders: list[str] = []
    for rel, source in production_sources():
        offenders += role_bypass_offenders(source, rel)
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "from rest_framework.permissions import IsAdminUser",
        "permission_classes = [IsAdminUser]",
        "permission_classes = [permissions.DjangoModelPermissions]",
        "x = permissions.DjangoModelPermissionsOrAnonReadOnly",
        "user.has_perm('a.b')",
        "request.user.has_perms(['a.b'])",
        "user.has_module_perms('a')",
        "DEFAULT = ['rest_framework.permissions.IsAdminUser']",
    ],
)
def test_ban_detects_offenders(snippet: str) -> None:
    assert role_bypass_offenders(snippet, "x.py")


def test_ban_ignores_clean_code() -> None:
    assert role_bypass_offenders("permission_classes = [IsAuthenticated]", "x.py") == []
