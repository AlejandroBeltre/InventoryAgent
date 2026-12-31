"""S2-25: the OpenAPI schema. The committed backend/openapi.yaml must match the code, generation
must be warning-free and deterministic, every API route must be documented, the documented bodies
must match real responses, and GET /api/schema/ must follow the exposure rule."""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
from functools import cache
from typing import Any

import pytest
import yaml
from django.urls import reverse
from drf_spectacular.validation import validate_schema
from rest_framework.renderers import BrowsableAPIRenderer
from rest_framework.test import APIClient

from core.openapi import REGENERATE_COMMAND, SCHEMA_FILE, build_schema, render_schema
from tests.auth_helpers import login
from tests.harness.routes import enumerate_routes
from tests.harness.world import World
from tests.test_auth_settings_and_i18n import PROD, settings_run

BACKEND = SCHEMA_FILE.parent
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


@cache
def committed_text() -> str:
    return SCHEMA_FILE.read_bytes().decode("utf-8").replace("\r\n", "\n")


@cache
def committed() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(committed_text())
    return loaded


def properties(component: str) -> set[str]:
    return set(committed()["components"]["schemas"][component]["properties"])


# ---- drift, warnings, determinism --------------------------------------------------------------


def test_committed_schema_matches_the_code() -> None:
    generated = render_schema()
    if generated != committed_text():
        diff = "".join(
            list(
                difflib.unified_diff(
                    committed_text().splitlines(keepends=True),
                    generated.splitlines(keepends=True),
                    "openapi.yaml (committed)",
                    "openapi.yaml (generated from the code)",
                )
            )[:60]
        )
        pytest.fail(
            "backend/openapi.yaml is out of date with the API code. Regenerate it with "
            f"`{REGENERATE_COMMAND}` and commit the result. First lines of the difference:\n"
            + diff,
            pytrace=False,
        )


def test_generation_is_warning_free_and_the_schema_is_valid_openapi() -> None:
    schema = build_schema()  # raises SchemaGenerationProblem on any drf-spectacular warning
    validate_schema(schema)
    assert schema["openapi"].startswith("3.")


def test_generation_is_deterministic_across_processes() -> None:
    """A fresh interpreter with a different hash seed produces the same bytes."""
    env = {**os.environ, "PYTHONHASHSEED": "12345", "DJANGO_DEBUG": "1"}
    env.pop("DJANGO_SETTINGS_MODULE", None)
    out = subprocess.run(  # noqa: S603 - fixed argv, our own module
        [sys.executable, "-m", "core.export_openapi", "--stdout"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        check=True,
        timeout=300,
    )
    assert out.stdout.decode("utf-8") == render_schema()


# ---- coverage of the API ------------------------------------------------------------------------


def _openapi_path(route: str) -> str:
    path = "/" + route.replace("^", "").removesuffix("$")
    path = re.sub(r"\(\?P<pk>[^)]*\)", "{id}", path)
    return re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", path)


# The schema and the page that shows it describe the API; they are not part of it.
UNDOCUMENTED = {"api-schema", "api-docs"}


def test_every_api_route_is_documented_and_nothing_else() -> None:
    routes = {
        _openapi_path(r.route)
        for r in enumerate_routes("config.urls")
        if r.route.startswith("api/") and r.name not in UNDOCUMENTED
    }
    routes = {r for r in routes if "\\." not in r and "format" not in r}
    assert routes == set(committed()["paths"])


def _operations() -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (path, method, op)
        for path, item in committed()["paths"].items()
        for method, op in item.items()
        if method in HTTP_METHODS
    ]


def _resolve(response: dict[str, Any]) -> dict[str, Any]:
    ref = response.get("$ref")
    if ref is None:
        return response
    resolved: dict[str, Any] = committed()["components"]["responses"][ref.rsplit("/", 1)[1]]
    return resolved


def test_every_error_response_uses_the_error_body() -> None:
    for path, method, op in _operations():
        for status_code, response in op["responses"].items():
            if int(status_code) < 400:
                continue
            schema = _resolve(response)["content"]["application/json"]["schema"]
            assert schema == {"$ref": "#/components/schemas/Error"}, (path, method, status_code)


def test_error_component_matches_the_exception_handler() -> None:
    error = committed()["components"]["schemas"]["Error"]
    assert error["required"] == ["code", "detail"]
    assert {"code", "detail", "errors", "retry_after", "param", "challenge"} <= set(
        error["properties"]
    )


def test_secured_operations_document_401_and_403_and_bodies_document_400() -> None:
    for path, method, op in _operations():
        secured = any(requirement for requirement in op.get("security", []))
        if secured:
            assert {"401", "403"} <= set(op["responses"]), (path, method)
        if "requestBody" in op:
            assert "400" in op["responses"], (path, method)
        if "{id}" in path:
            assert "404" in op["responses"], (path, method)


def test_security_schemes_and_public_endpoints() -> None:
    schemes = committed()["components"]["securitySchemes"]
    assert schemes["jwtAuth"] == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
        "description": schemes["jwtAuth"]["description"],
    }
    assert schemes["jwtOrEnrolChallenge"]["scheme"] == "bearer"
    public = {
        path
        for path, method, op in _operations()
        if not any(requirement for requirement in op.get("security", []))
    }
    assert public == {
        "/api/auth/login/",
        "/api/auth/token/refresh/",
        "/api/auth/password/reset/",
        "/api/auth/password/reset/confirm/",
        "/api/auth/mfa/verify/",
    }
    enrol = committed()["paths"]["/api/auth/mfa/enroll/begin/"]["post"]["security"]
    assert enrol == [{"jwtOrEnrolChallenge": []}]


def test_refresh_documents_the_cookie_and_the_csrf_header() -> None:
    params = committed()["paths"]["/api/auth/token/refresh/"]["post"]["parameters"]
    by_name = {(p["in"], p["name"]): p for p in params}
    assert by_name["cookie", "refresh_token"]["required"] is True
    header = by_name["header", "X-Auth-Refresh"]
    assert header["required"] is True
    assert header["schema"] == {"type": "string", "enum": ["1"]}


def test_strict_field_types() -> None:
    schemas = committed()["components"]["schemas"]
    cost = schemas["SupplierPartRequest"]["properties"]["unit_cost"]
    assert cost == {"type": "string", "format": "decimal", "pattern": r"^\d{1,10}(?:\.\d{1,4})?$"}
    assert re.fullmatch(cost["pattern"], "12.5")
    assert not re.fullmatch(cost["pattern"], "-1")
    assert not re.fullmatch(cost["pattern"], "1e3")
    assert schemas["SaleRequest"]["properties"]["date"] == {"type": "string", "format": "date"}
    assert schemas["Sale"]["properties"]["id"]["type"] == "integer"
    assert schemas["SaleRequest"]["properties"]["item"] == {"type": "integer", "minimum": 1}
    detail = committed()["paths"]["/api/items/{id}/"]["get"]["parameters"]
    assert detail[0]["schema"] == {"type": "integer", "minimum": 1}


def test_list_parameters_are_typed() -> None:
    params = {
        p["name"]: p["schema"]
        for p in committed()["paths"]["/api/stock-records/"]["get"]["parameters"]
    }
    assert params["page_size"] == {"type": "integer", "minimum": 1, "maximum": 100}
    assert params["date_from"] == {"type": "string", "format": "date"}
    assert params["is_stockout"] == {"type": "boolean"}
    assert params["source"] == {"type": "string", "enum": ["count", "system"]}
    assert params["item"]["type"] == "integer"
    assert params["ordering"]["maxItems"] == 3
    assert "-as_of_date" in params["ordering"]["items"]["enum"]


# ---- the documented bodies match real responses -------------------------------------------------


def test_login_me_and_error_bodies_match_the_schema(world: World) -> None:
    user = world.a.users["buyer"]  # no MFA required for the buyer role
    response = login(user.email)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == properties("TokenWithUser")
    assert set(body["user"]) == properties("CurrentUser")
    assert set(body["user"]["tenant"]) == properties("TenantSummary")

    me = World.client_for(user).get(reverse("accounts:me")).json()
    assert set(me) == properties("CurrentUser")

    status_ = World.client_for(user).get(reverse("accounts:mfa-status")).json()
    assert set(status_) == properties("MfaStatus")
    assert set(status_["step_up"]) == properties("MfaStepUpState")

    failed = login(user.email, "wrong-password").json()
    assert {"code", "detail"} <= set(failed) <= properties("Error")
    invalid = login("not-an-email").json()
    assert set(invalid) == {"code", "detail", "errors"}


def test_catalog_bodies_match_the_schema(world: World) -> None:
    client = World.client_for(world.a.users["admin"])
    page = client.get(reverse("catalog:item-list")).json()
    assert set(page) == properties("PaginatedItemRowList")
    assert set(page["results"][0]) == properties("ItemRow")
    sale = client.get(reverse("history:sale-list")).json()["results"][0]
    assert set(sale) == properties("Sale")
    bad = client.get(reverse("catalog:item-list"), {"nope": "1"}).json()
    assert {"code", "detail", "param"} == set(bad)


# ---- no HTML pages ------------------------------------------------------------------------------

BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


def test_only_the_docs_page_can_render_html() -> None:
    html = {
        r.name
        for r in enumerate_routes("config.urls")
        for renderer in getattr(getattr(r.callback, "cls", None), "renderer_classes", [])
        if "html" in renderer.media_type or issubclass(renderer, BrowsableAPIRenderer)
    }
    assert html == {"api-docs"}


@pytest.mark.parametrize("accept", [BROWSER_ACCEPT, "text/html"])
def test_a_browser_never_gets_html_from_an_api_route(
    settings: Any, world: World, accept: str
) -> None:
    """Every API route, as a stranger and signed in, for a page load and for OPTIONS."""
    settings.API_SCHEMA_ENABLED = False
    paths = {
        re.sub(r"\{\w+\}", "1", _openapi_path(r.route))
        for r in enumerate_routes("config.urls")
        if r.route.startswith("api/") and "format" not in r.route
    }
    assert {"/api/auth/login/", "/api/auth/me/", "/api/items/1/"} <= paths
    wrong = []
    for client in (APIClient(), World.client_for(world.a.users["admin"])):
        for path in sorted(paths):
            for method in (client.get, client.options):
                response = method(path, HTTP_ACCEPT=accept)
                kind = response.headers.get("Content-Type", "")
                if "html" in kind or response.status_code >= 500:
                    wrong.append((path, response.status_code, kind))
    assert wrong == []


# ---- GET /api/schema/ exposure ------------------------------------------------------------------


def test_schema_endpoint_is_off_by_default_without_debug(settings: Any, world: World) -> None:
    settings.API_SCHEMA_ENABLED = False
    url = reverse("api-schema")
    for client in (APIClient(), World.client_for(world.a.users["admin"])):
        response = client.get(url)
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"


def test_schema_endpoint_needs_a_tenant_member_when_on(settings: Any, world: World) -> None:
    settings.API_SCHEMA_ENABLED = True
    url = reverse("api-schema")
    assert APIClient().get(url).status_code in (401, 403)
    assert World.client_for(world.no_membership).get(url).status_code == 403
    assert World.client_for(world.c.users["admin"]).get(url).status_code == 403  # inactive tenant
    client = World.client_for(world.a.users["viewer"])
    response = client.get(url)
    assert response.status_code == 200
    assert yaml.safe_load(response.content) == committed()
    as_json = client.get(url, {"format": "json"})
    assert as_json.status_code == 200
    assert as_json.json() == committed()
    assert response["Cache-Control"] == "no-store"


def test_swagger_ui_is_available_without_api_auth_when_enabled(settings: Any) -> None:
    settings.API_SCHEMA_ENABLED = True

    response = APIClient().get(reverse("api-docs"))

    assert response.status_code == 200
    assert b"swagger-ui-bundle.js" in response.content
    assert b"Enter your Bearer token" in response.content
    assert b"/api/schema/" in response.content


def test_swagger_ui_is_the_same_page_for_everyone_and_holds_no_schema(
    settings: Any, world: World
) -> None:
    """Why the page may be public: it says nothing about the caller, a tenant or the API."""
    settings.API_SCHEMA_ENABLED = True
    url = reverse("api-docs")

    anonymous = APIClient().get(url)
    member = World.client_for(world.a.users["admin"]).get(url)

    assert anonymous.status_code == member.status_code == 200
    page, member_page = (
        # Django's CSRF value is random in every response.
        re.sub(r'(\["X-CSRFTOKEN"\] = )"\w{64}"', r"\1CSRF", r.content.decode())
        for r in (anonymous, member)
    )
    assert page == member_page
    leaked = [path for path in committed()["paths"] if path in page]
    assert leaked == []
    assert "http://" not in page and "https://" not in page  # every asset is served from here
    refused = APIClient().post(url)
    assert refused.status_code == 405
    assert refused.json()["code"] == "method_not_allowed"


def test_swagger_ui_is_off_when_schema_is_off(settings: Any) -> None:
    settings.API_SCHEMA_ENABLED = False

    response = APIClient().get(reverse("api-docs"))

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_schema_setting_defaults_follow_debug() -> None:
    """Off unless DJANGO_DEBUG is on, and parsed strictly (a typo fails startup)."""
    expr = "s.API_SCHEMA_ENABLED"
    unset = {"API_SCHEMA_ENABLED": None}
    assert settings_run({**PROD, **unset}, expr).stdout.strip() == "False"
    assert settings_run({"DJANGO_DEBUG": "1", **unset}, expr).stdout.strip() == "True"
    off = settings_run({"DJANGO_DEBUG": "1", "API_SCHEMA_ENABLED": "0"}, expr)
    assert off.stdout.strip() == "False"
    on = settings_run({**PROD, "API_SCHEMA_ENABLED": "1"}, expr)
    assert on.stdout.strip() == "True"
    typo = settings_run({"DJANGO_DEBUG": "1", "API_SCHEMA_ENABLED": "enabled"}, expr)
    assert typo.returncode != 0
    assert "API_SCHEMA_ENABLED" in typo.stderr
