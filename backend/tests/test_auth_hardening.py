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
# These two tests are a REGRESSION PIN of today's behaviour, not a design decision.
# Whether a tenant-required permission becomes the DRF default (so that views with
# only IsAuthenticated get a clean 403 instead of TenantContextMissing) is an open
# owner/security decision; do not weaken them and do not change the setting here.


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
    from accounts.models import User
    from tenants.context import tenant_context

    from tests.membership_helpers import member

    user = User.objects.create_superuser("su-viewer@example.com", "pw")
    member(user, world.a.tenant, "viewer")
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
    "PermissionRequiredMixin",
    "permission_required",
}
BANNED_PERMISSION_METHODS = {
    "has_perm",
    "has_perms",
    "has_module_perms",
    "get_all_permissions",
    "get_user_permissions",
    "get_group_permissions",
    "user_permissions",
}
BANNED_ALL = BANNED_PERMISSION_CLASSES | BANNED_PERMISSION_METHODS
# Reading these flags in code is a role bypass in waiting (`if user.is_superuser: ...`).
# accounts/models.py is exempt: it defines the fields and the manager that sets them.
BYPASS_FLAGS = {"is_superuser", "is_staff"}
FLAG_EXEMPT = {"accounts/models.py"}


def _constant_str(node: ast.AST) -> str | None:
    """A string constant, or the static concatenation of two string constants."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _constant_str(node.left), _constant_str(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def role_bypass_offenders(source: str, rel: str) -> list[str]:
    """Use of Django's permission machinery, which grants superusers a bypass of roles.

    This is a TRIPWIRE, not a proof: it finds the static forms (names, attributes,
    imports, string constants, getattr/hasattr strings, constant concatenation) and
    cannot see dynamic construction. The behavioural proof is the superuser tests.
    """
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Name) and node.id in BANNED_ALL:
            found.append(f"{rel}:{line} {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr in BANNED_ALL:
                found.append(f"{rel}:{line} .{node.attr}")
            elif node.attr in BYPASS_FLAGS and rel not in FLAG_EXEMPT:
                found.append(f"{rel}:{line} .{node.attr}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith("django.contrib.admin"):
                found.append(f"{rel}:{line} import {module}")
            for alias in node.names:
                if alias.name in BANNED_ALL or (
                    module == "django.contrib" and alias.name == "admin"
                ):
                    found.append(f"{rel}:{line} import {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("django.contrib.admin"):
                    found.append(f"{rel}:{line} import {alias.name}")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name in BANNED_ALL:
                found.append(f"{rel}:{line} def {node.name}")
        text = _constant_str(node)
        if text is not None:
            tail = text.rsplit(".", 1)[-1]
            if tail in BANNED_ALL or text.startswith("django.contrib.admin"):
                found.append(f"{rel}:{line} '{text}'")
    return found


def test_runtime_settings_have_no_role_bypass_permission(settings: Any) -> None:
    """Catches settings an AST scan cannot see (environment-driven values)."""
    classes = settings.REST_FRAMEWORK.get("DEFAULT_PERMISSION_CLASSES", [])
    assert not [c for c in classes if str(c).rsplit(".", 1)[-1] in BANNED_ALL]
    assert "django.contrib.admin" not in settings.INSTALLED_APPS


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
        "getattr(user, 'has_perm')('x')",
        "from django.contrib.auth.decorators import permission_required",
        "class V(PermissionRequiredMixin): pass",
        "if user.is_superuser: pass",
        "x = 'IsAdmin' + 'User'",
        "from django.contrib import admin",
        "import django.contrib.admin",
        "user.get_all_permissions()",
    ],
)
def test_ban_detects_offenders(snippet: str) -> None:
    assert role_bypass_offenders(snippet, "x.py")


def test_ban_ignores_clean_code() -> None:
    assert role_bypass_offenders("permission_classes = [IsAuthenticated]", "x.py") == []
