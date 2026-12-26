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
        url_name=good.url_name,
        kind="list",
        model=good.model,
        seed=good.seed,
        marker=good.marker,
        unpaginated_reason=good.unpaginated_reason,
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


# ---- S2-13: differential leak check for list endpoints (S1-06 review gap G1) --------


def _widget_list(world: World) -> tuple[Endpoint, Any, Any]:
    from tests.harness import scenarios as s

    registry, _ = build_registry()
    lst = next(e for e in registry.endpoints if e.url_name == "widget-list")
    victim_obj = s.seed(lst, world.b.tenant)
    s.seed(lst, world.a.tenant)
    client = World.client_for(world.a.users["admin"])
    return lst, victim_obj, client


def _differential(world: World) -> None:
    from tests.harness import scenarios as s

    lst, victim_obj, client = _widget_list(world)
    s.assert_list_independent_of_victim(
        lst, client, world.b.tenant, victim_obj, s.url_for(lst, victim_obj), "meta"
    )


def test_s2_13_correct_scoped_list_passes_the_differential(api: None, world: World) -> None:
    _differential(world)


def test_s2_13_all_tenant_count_in_a_header_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The G1 case: X-Total carries the all-tenant count, no marker anywhere."""
    original = testapi.WidgetViewSet.list

    def list_with_total_header(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        from tests.testapp.models import Widget

        response = original(self, request, *a, **kw)
        response["X-Total"] = str(Widget.objects.all_tenants().count())
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", list_with_total_header)
    with pytest.raises(AssertionError, match=r"differential leak.*X-Total|x-total"):
        _differential(world)


def test_s2_13_header_count_is_flagged_by_the_full_member_scenario(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The marker scans and own-count check pass this view; only the differential fails it."""
    original = testapi.WidgetViewSet.list

    def list_with_total_header(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        from tests.testapp.models import Widget

        response = original(self, request, *a, **kw)
        response["X-Total"] = str(Widget.objects.all_tenants().count())
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", list_with_total_header)
    registry, _ = build_registry()
    lst = next(e for e in registry.endpoints if e.url_name == "widget-list")
    with pytest.raises(AssertionError, match="differential leak"):
        run_member_scenarios(lst, world, world.a, world.b)


def test_s2_13_count_in_the_body_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A count under a key the own-count check does not know about."""
    from rest_framework.response import Response

    original = testapi.WidgetViewSet.list

    def list_with_meta(self: Any, request: Any, *a: Any, **kw: Any) -> Response:
        from tests.testapp.models import Widget

        rows = original(self, request, *a, **kw).data
        return Response(
            {"results": rows, "meta": {"visible_in_system": Widget.objects.all_tenants().count()}}
        )

    monkeypatch.setattr(testapi.WidgetViewSet, "list", list_with_meta)
    with pytest.raises(AssertionError, match="differential leak.*visible_in_system"):
        _differential(world)


def test_s2_13_count_in_a_cookie_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cookie carrying the all-tenant count is compared exactly (S2-13 review F5)."""
    original = testapi.WidgetViewSet.list

    def list_with_cookie(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        from tests.testapp.models import Widget

        response = original(self, request, *a, **kw)
        response.set_cookie("visible_total", str(Widget.objects.all_tenants().count()))
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", list_with_cookie)
    with pytest.raises(AssertionError, match="differential leak.*cookies"):
        _differential(world)


def test_s2_13_a_leak_only_visible_in_head_content_length_is_flagged(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Content-Length is deliberately not normalised: a HEAD has no body to compare."""
    from rest_framework.response import Response

    original = testapi.WidgetViewSet.list

    def padded(self: Any, request: Any, *a: Any, **kw: Any) -> Response:
        from tests.testapp.models import Widget

        rows = original(self, request, *a, **kw).data
        return Response({"results": rows, "pad": "x" * Widget.objects.all_tenants().count()})

    monkeypatch.setattr(testapi.WidgetViewSet, "list", padded)
    with pytest.raises(AssertionError, match="differential leak"):
        _differential(world)


def test_s2_13_unexplained_nondeterminism_fails_loudly(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uuid

    from rest_framework.response import Response

    original = testapi.WidgetViewSet.list

    def with_request_id(self: Any, request: Any, *a: Any, **kw: Any) -> Response:
        response: Response = original(self, request, *a, **kw)
        response["X-Request-ID"] = uuid.uuid4().hex
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", with_request_id)
    with pytest.raises(AssertionError, match="nondeterministic"):
        _differential(world)


def test_s2_13_the_fingerprint_is_exact_nothing_is_normalised() -> None:
    """S2-13 review F3 and F4: the Date mask and the cookie masks are gone, the reason phrase and
    every cookie attribute are compared. A change in any one of them is a difference."""
    from django.http import HttpResponse

    from tests.harness.scenarios import response_fingerprint

    def make(
        date: str = "Mon",
        token: str = "a" * 32,
        expires: str = "e1",
        total: str = "3",
        reason: str = "OK",
    ) -> HttpResponse:
        r = HttpResponse("body", reason=reason)
        r["Date"] = date
        r["X-Total"] = total
        r.set_cookie("csrftoken", token)
        r.cookies["csrftoken"]["expires"] = expires
        return r

    base = response_fingerprint(make())
    assert base == response_fingerprint(make())
    for change in (
        {"date": "Tue"},  # was N1
        {"token": "B" * 64},  # was N2 (token value)
        {"expires": "e2"},  # was N2 (expiry)
        {"total": "4"},
        {"reason": "Count 7"},  # reason phrase (F4)
    ):
        assert base != response_fingerprint(make(**change)), change


def test_s2_13_harness_has_no_normalisation_left() -> None:
    import inspect

    from tests.harness import scenarios

    source = inspect.getsource(scenarios)
    for gone in ("_CSRF_TOKEN", "_SESSION_KEY", "_TOKEN_COOKIES", '"<token>"', '!= "date"'):
        assert gone not in source, gone


def test_s2_13_the_differential_runs_in_the_full_scenario_for_every_role(
    api: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.harness import scenarios as s

    calls: list[str] = []
    original = s.assert_list_independent_of_victim

    def spy(*args: Any, **kwargs: Any) -> None:
        calls.append(args[-1])
        original(*args, **kwargs)

    monkeypatch.setattr(s, "assert_list_independent_of_victim", spy)
    registry, _ = build_registry()
    lst = next(e for e in registry.endpoints if e.url_name == "widget-list")
    run_all_scenarios(lst, world)
    from accounts.roles import Role

    expected_members = {
        f"{role.value}@{actor} vs {victim}"
        for role in Role
        for actor, victim in (("a", "b"), ("b", "a"))
    }
    outsiders = {
        "anonymous",
        "no-membership",
        "superuser",
        "inactive-membership",
        "deactivated-tenant",
    }
    assert expected_members | outsiders <= set(calls)
    assert len([c for c in calls if "@" in c]) == len(expected_members)
    assert len(calls) == len(expected_members) + len(outsiders)  # each exactly once
