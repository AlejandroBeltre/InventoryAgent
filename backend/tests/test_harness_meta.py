"""S1-06 meta-tests: prove the harness catches what it claims to catch."""

from __future__ import annotations

from typing import Any

import pytest
from django.http import HttpRequest, JsonResponse

from core.health import health
from tests.harness.registry import Allowlist, Endpoint, Registry, find_coverage_problems
from tests.harness.routes import Route, enumerate_routes
from tests.harness.scenarios import run_all_scenarios, run_member_scenarios, run_outsider_scenarios
from tests.harness.world import World
from tests.testapp import api as testapi
from tests.testapp.harness_registry import build_registry, token_routes_allowlisted

URLCONF = "tests.testapp.api_urls"


@pytest.fixture
def api(settings: Any) -> None:
    settings.ROOT_URLCONF = URLCONF


def test_enumeration_sees_router_routes_and_plain_paths() -> None:
    routes = enumerate_routes(URLCONF)
    names = {r.name for r in routes}
    assert {"widget-list", "widget-detail", "public", "new-endpoint"} <= names
    # DRF format-suffix variants are separate patterns sharing the name.
    assert sum(1 for r in routes if r.name == "widget-detail") >= 2


def test_production_urlconf_is_enumerated() -> None:
    assert "health" in {r.route for r in enumerate_routes("config.urls")}


def test_unregistered_route_fails_the_enumeration() -> None:
    registry, allowlist = build_registry(include_leaky=True)
    token_routes_allowlisted(allowlist)
    problems = find_coverage_problems(enumerate_routes(URLCONF), registry, allowlist)
    assert len(problems) == 1
    assert "new-endpoint/" in problems[0] and "no cross-tenant coverage" in problems[0]


def test_registering_it_clears_the_problem_and_stale_entries_fail() -> None:
    registry, allowlist = build_registry(include_leaky=True)
    token_routes_allowlisted(allowlist)
    allowlist.allow("new-endpoint", "Test-only.", view=testapi.unregistered)
    routes = enumerate_routes(URLCONF)
    assert find_coverage_problems(routes, registry, allowlist) == []
    allowlist.allow("long-gone", "Stale on purpose.", view=health)
    problems = find_coverage_problems(routes, registry, allowlist)
    assert any("long-gone" in p and "stale" in p for p in problems)


def test_unnamed_route_cannot_be_covered() -> None:
    unnamed = Route("mystery/", None, lambda r: None)
    problems = find_coverage_problems([unnamed], Registry(), Allowlist())
    assert problems and "must be named" in problems[0]


def test_allowlist_requires_a_reason() -> None:
    with pytest.raises(ValueError):
        Allowlist().allow("health", "   ", view=health)


def test_registry_rejects_duplicates() -> None:
    registry, _ = build_registry()
    with pytest.raises(ValueError):
        registry.register(registry.endpoints[0])


# ---- the correct view passes every scenario ------------------------------------


def test_correct_scoped_view_passes_all_scenarios(api: None, world: World) -> None:
    registry, _ = build_registry()
    assert len(registry.endpoints) == 2
    for endpoint in registry.endpoints:
        run_all_scenarios(endpoint, world)


# ---- the deliberately leaky view must be flagged -----------------------------


@pytest.mark.parametrize("kind", ["list", "detail"])
def test_leaky_view_is_flagged(api: None, world: World, kind: str) -> None:
    registry, _ = build_registry(include_leaky=True)
    leaky = next(e for e in registry.endpoints if e.url_name == f"leaky-widget-{kind}")
    with pytest.raises(AssertionError, match="leaked another tenant's data|not in \\[403"):
        run_member_scenarios(leaky, world, world.a, world.b)


def test_leaky_detail_is_flagged_for_read_write_and_delete_individually(
    api: None, world: World
) -> None:
    from tests.harness import scenarios as s

    registry, _ = build_registry(include_leaky=True)
    leaky = next(e for e in registry.endpoints if e.url_name == "leaky-widget-detail")
    other = s.seed(leaky, world.b.tenant)
    client = World.client_for(world.a.users["admin"])
    with pytest.raises(AssertionError, match=r"not in \[403, 404, 405\]"):
        s.assert_cannot_read(leaky, client, other, "meta")
    for check in (s.assert_cannot_write, s.assert_cannot_delete):
        with pytest.raises(AssertionError, match="raised TenantMismatch"):
            check(leaky, client, other, "meta")


def test_leaky_list_is_flagged_by_the_list_helper(api: None, world: World) -> None:
    from tests.harness import scenarios as s

    registry, _ = build_registry(include_leaky=True)
    leaky = next(e for e in registry.endpoints if e.url_name == "leaky-widget-list")
    other = s.seed(leaky, world.b.tenant)
    client = World.client_for(world.a.users["admin"])
    url = s.url_for(leaky, other)
    with pytest.raises(AssertionError, match="leaked"):
        s.assert_list_excludes_other_tenant(leaky, client, world.b.tenant, url, "meta")


def test_outsider_scenarios_pass_for_correct_view_and_catch_open_access(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rest_framework.permissions import AllowAny

    from tests.testapp import api as testapi

    registry, _ = build_registry()
    endpoint = registry.endpoints[0]
    run_outsider_scenarios(endpoint, world)
    # An endpoint that forgets authentication must be flagged for anonymous users.
    monkeypatch.setattr(testapi.WidgetViewSet, "get_permissions", lambda self: [AllowAny()])
    with pytest.raises(AssertionError, match="raised TenantContextMissing"):
        run_outsider_scenarios(endpoint, world)


# ---- security review follow-ups (S1-06 review F1-F6) ------------------------------


def _leak_view(request: HttpRequest) -> JsonResponse:
    return JsonResponse({})


def test_f1_other_view_reusing_an_allowlisted_name_is_reported() -> None:
    from tests.harness.endpoints import ALLOWLIST

    routes = [
        Route("health", "health", health),
        Route("leak/", "health", _leak_view),  # probe: same name, different view
    ]
    problems = find_coverage_problems(routes, Registry(), ALLOWLIST)
    assert any("shared by different views" in p for p in problems)
    assert any("not the pinned" in p for p in problems)


def test_f1_other_view_reusing_a_registered_name_is_reported() -> None:
    registry, allowlist = build_registry()
    routes = [
        *enumerate_routes(URLCONF),
        Route("leak/", "widget-list", _leak_view),
    ]
    problems = find_coverage_problems(routes, registry, allowlist)
    assert any("'widget-list' is shared by different views" in p for p in problems)


def test_f1_format_suffix_variants_of_one_view_are_not_collisions() -> None:
    registry, allowlist = build_registry(include_leaky=True)
    token_routes_allowlisted(allowlist)
    allowlist.allow("new-endpoint", "Test-only.", view=testapi.unregistered)
    assert find_coverage_problems(enumerate_routes(URLCONF), registry, allowlist) == []


def test_f3_bad_payload_cannot_make_create_checks_vacuous(api: None, world: World) -> None:
    registry, _ = build_registry()
    good = next(e for e in registry.endpoints if e.url_name == "widget-list")
    empty = Endpoint(
        url_name=good.url_name, kind="list", model=good.model, seed=good.seed, marker=good.marker
    )  # default payload {} -> serializer answers 400
    with pytest.raises(AssertionError, match="own-tenant create expected 201, got 400"):
        run_member_scenarios(empty, world, world.a, world.b)


def test_f3_read_only_endpoint_needs_a_reason() -> None:
    registry, _ = build_registry()
    good = registry.endpoints[0]
    with pytest.raises(ValueError, match="read_only_reason"):
        Endpoint(
            url_name="x",
            kind="list",
            model=good.model,
            seed=good.seed,
            marker=good.marker,
            writable=False,
        )


def test_f4_header_leak_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rest_framework.response import Response

    original = testapi.WidgetViewSet.list

    def list_with_header(self: Any, request: Any, *a: Any, **kw: Any) -> Response:
        response: Response = original(self, request, *a, **kw)
        from tests.harness.scenarios import markers_of

        response["X-Debug"] = ",".join(markers_of(self_endpoint, world.b.tenant))
        return response

    registry, _ = build_registry()
    self_endpoint = next(e for e in registry.endpoints if e.url_name == "widget-list")
    monkeypatch.setattr(testapi.WidgetViewSet, "list", list_with_header)
    with pytest.raises(AssertionError, match="leaked another tenant's data"):
        run_member_scenarios(self_endpoint, world, world.a, world.b)


def test_f4_escaped_non_ascii_marker_is_found() -> None:
    from django.http import JsonResponse as JR

    from tests.harness.scenarios import _leaked

    response = JR({"name": "Caf\u00e9-secret"})  # serialised as \u00e9 escape
    assert b"\\u00e9" in response.content
    assert _leaked(["Caf\u00e9-secret"], response) == ["Caf\u00e9-secret"]  # type: ignore[arg-type]


def test_f4_existence_oracle_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """403 for ids that exist elsewhere, 404 for ids that exist nowhere, is an oracle."""
    from rest_framework.exceptions import PermissionDenied

    original = testapi.WidgetViewSet.get_object

    def oracle(self: Any) -> Any:
        from tests.testapp.models import Widget

        if Widget.objects.all_tenants().filter(pk=self.kwargs["pk"]).exists():
            try:
                return original(self)
            except Exception:
                raise PermissionDenied() from None
        return original(self)

    registry, _ = build_registry()
    detail = next(e for e in registry.endpoints if e.url_name == "widget-detail")
    monkeypatch.setattr(testapi.WidgetViewSet, "get_object", oracle)
    from tests.harness import scenarios as s

    other = s.seed(detail, world.b.tenant)
    client = World.client_for(world.a.users["admin"])
    with pytest.raises(AssertionError, match="reveals which ids exist"):
        s.assert_no_existence_oracle(detail, client, other, "meta")


def test_f4_list_count_leak_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rest_framework.response import Response

    from tests.harness import scenarios as s

    original = testapi.WidgetViewSet.list

    def list_with_total(self: Any, request: Any, *a: Any, **kw: Any) -> Response:
        rows = original(self, request, *a, **kw).data
        from tests.testapp.models import Widget

        return Response({"count": Widget.objects.all_tenants().count(), "results": rows})

    monkeypatch.setattr(testapi.WidgetViewSet, "list", list_with_total)
    registry, _ = build_registry()
    lst = next(e for e in registry.endpoints if e.url_name == "widget-list")
    s.seed(lst, world.a.tenant)
    s.seed(lst, world.b.tenant)
    client = World.client_for(world.a.users["admin"])
    with pytest.raises(AssertionError, match="count="):
        s.assert_list_counts_own(lst, client, world.a.tenant, "/widgets/", "meta")


def test_f6_update_through_unscoped_route_is_caught_by_the_snapshot(
    api: None, world: World
) -> None:
    from tests.harness import scenarios as s

    registry, _ = build_registry(include_leaky=True)
    leak = next(e for e in registry.endpoints if e.url_name == "update-leak-widget-detail")
    other = s.seed(leak, world.b.tenant)
    client = World.client_for(world.a.users["admin"])
    with pytest.raises(AssertionError, match="changed another tenant's data"):
        s.assert_cannot_write(leak, client, other, "meta")


def test_f5_world_has_inactive_and_deactivated_outsiders(world: World) -> None:
    assert world.inactive_member.get_active_tenant() is None
    assert world.c.users["admin"].get_active_tenant() is None
    assert world.a.users["admin"].get_active_tenant() == world.a.tenant


def test_f9_source_scan_exclusions_are_exact() -> None:
    from tests.harness.sources import is_production

    assert not is_production(("tests", "x.py"))
    assert not is_production(("accounts", "migrations", "0001_initial.py"))
    assert is_production(("accounts", "tests", "x.py"))
    assert is_production(("foo", "venv", "x.py"))
    assert is_production(("accounts", "models.py"))
