"""S1-06 meta-tests: prove the harness catches what it claims to catch."""

from __future__ import annotations

from typing import Any

import pytest

from tests.harness.registry import Allowlist, Registry, find_coverage_problems
from tests.harness.routes import enumerate_routes
from tests.harness.scenarios import run_all_scenarios, run_member_scenarios, run_outsider_scenarios
from tests.harness.world import World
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
    allowlist.allow("new-endpoint", "Test-only.")
    routes = enumerate_routes(URLCONF)
    assert find_coverage_problems(routes, registry, allowlist) == []
    allowlist.allow("long-gone", "Stale on purpose.")
    problems = find_coverage_problems(routes, registry, allowlist)
    assert any("long-gone" in p and "stale" in p for p in problems)


def test_unnamed_route_cannot_be_covered() -> None:
    from tests.harness.routes import Route

    unnamed = Route("mystery/", None, lambda r: None)
    problems = find_coverage_problems([unnamed], Registry(), Allowlist())
    assert problems and "must be named" in problems[0]


def test_allowlist_requires_a_reason() -> None:
    with pytest.raises(ValueError):
        Allowlist().allow("health", "   ")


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
    with pytest.raises(AssertionError):
        run_member_scenarios(leaky, world, world.a, world.b)


def test_leaky_detail_is_flagged_for_read_write_and_delete_individually(
    api: None, world: World
) -> None:
    from tests.harness import scenarios as s

    registry, _ = build_registry(include_leaky=True)
    leaky = next(e for e in registry.endpoints if e.url_name == "leaky-widget-detail")
    other = s.seed(leaky, world.b.tenant)
    client = World.client_for(world.a.users["admin"])
    for check in (s.assert_cannot_read, s.assert_cannot_write, s.assert_cannot_delete):
        with pytest.raises(AssertionError):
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
    with pytest.raises(AssertionError):
        run_outsider_scenarios(endpoint, world)
