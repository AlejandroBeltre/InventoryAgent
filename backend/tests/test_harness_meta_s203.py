"""S2-03 meta-tests for the harness gates closed by this task (S2-13 review F1 to F5).

F1  threshold leaks at a page boundary; F2  the seeded row must be visible in the victim's own
list; F3/F4  nothing normalised, reason phrase compared (test_harness_meta.py); F5  meta-test gaps
(a HEAD-only leak, a leak behind a query parameter). Plus the contract added for foreign keys,
resources without delete, and the own-tenant positive-control body.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.harness import scenarios as s
from tests.harness.registry import Endpoint
from tests.harness.scenarios import run_all_scenarios, run_member_scenarios
from tests.harness.world import World
from tests.testapp import api as testapi
from tests.testapp.harness_registry import (
    paged_widget_endpoint,
    part_endpoint,
)
from tests.testapp.models import Widget

PAGED_URLCONF = "tests.testapp.paged_urls"
PLAIN_URLCONF = "tests.testapp.api_urls"


@pytest.fixture
def paged(settings: Any) -> None:
    settings.ROOT_URLCONF = PAGED_URLCONF


@pytest.fixture
def plain(settings: Any) -> None:
    settings.ROOT_URLCONF = PLAIN_URLCONF


def _differential(
    world: World, endpoint: Endpoint, *, victim_client: bool = True, expect_ok: bool = True
) -> None:
    victim_obj = s.seed(endpoint, world.b.tenant)
    s.seed(endpoint, world.a.tenant)
    client = World.client_for(world.a.users["admin"])
    s.assert_list_independent_of_victim(
        endpoint,
        client,
        world.b.tenant,
        victim_obj,
        s.url_for(endpoint, victim_obj),
        "meta",
        victim_client=World.client_for(world.b.users["admin"]) if victim_client else None,
        expect_ok=expect_ok,
    )


# ---- correct views pass ------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["paged-widget", "part"])
def test_correct_paginated_views_pass_every_scenario(
    paged: None, world: World, prefix: str
) -> None:
    make = part_endpoint if prefix == "part" else paged_widget_endpoint
    for kind in ("list", "detail"):
        run_all_scenarios(make(prefix, kind), world)


# ---- F1: a leak that only exists at the page boundary ------------------------------------------


def test_f1_boundary_leak_is_invisible_to_one_extra_row_but_flagged_at_the_boundary(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = paged_widget_endpoint("boundary-widget", "list")
    # Without the boundary variants (the S2-13 check as it was) the leaky view passes: the
    # all-tenant total never crosses the default page size of 25 between n and n+1 rows.
    monkeypatch.setattr(s, "boundary_sizes", lambda endpoint: [])
    _differential(world, endpoint, expect_ok=False)
    monkeypatch.undo()
    # With them it fails, and the failure names the header.
    with pytest.raises(AssertionError, match=r"differential leak.*x-more"):
        _differential(world, endpoint)


def test_f1_boundary_leak_is_flagged_by_the_full_member_scenario(paged: None, world: World) -> None:
    endpoint = paged_widget_endpoint("boundary-widget", "list")
    with pytest.raises(AssertionError, match="differential leak"):
        run_member_scenarios(endpoint, world, world.a, world.b)


def test_f1_the_boundary_sizes_are_the_total_and_one_more(paged: None, world: World) -> None:
    endpoint = paged_widget_endpoint("paged-widget", "list")
    s.seed(endpoint, world.a.tenant)
    total = s.all_tenant_rows(endpoint)
    assert s.boundary_sizes(endpoint) == [total, total + 1]
    unpaged = Endpoint(
        url_name="x", kind="list", model=endpoint.model, seed=endpoint.seed, marker=endpoint.marker
    )
    assert s.boundary_sizes(unpaged) == []


def test_f1_a_world_too_big_for_one_page_fails_loudly(paged: None, world: World) -> None:
    endpoint = paged_widget_endpoint("paged-widget", "list", max_page_size=1)
    for _ in range(3):
        s.seed(endpoint, world.a.tenant)
    with pytest.raises(AssertionError, match="exceeds max_page_size=1"):
        _differential(world, endpoint)


def test_f1_a_boundary_request_that_is_refused_would_be_vacuous_and_fails(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rest_framework.exceptions import ValidationError

    def refuse(self: Any, request: Any) -> int:
        raise ValidationError("no")

    monkeypatch.setattr(testapi.WidgetPagination, "get_page_size", refuse)
    endpoint = paged_widget_endpoint("paged-widget", "list")
    with pytest.raises(AssertionError, match="boundary check would be vacuous"):
        _differential(world, endpoint)


# ---- F2: the seeded row must be visible in the victim's own list -------------------------------


def test_f2_a_seed_the_list_hides_cannot_make_the_check_vacuous(paged: None, world: World) -> None:
    visible = paged_widget_endpoint("filtered-widget", "list")
    hidden = paged_widget_endpoint(
        "filtered-widget",
        "list",
        seed=lambda tenant: Widget.objects.create(name=f"hidden-{tenant.slug}-x"),
    )
    victim_obj = s.seed(visible, world.b.tenant)  # shown by the list
    s.seed(visible, world.a.tenant)
    with pytest.raises(AssertionError, match="not visible in the victim's own list"):
        s.assert_list_independent_of_victim(
            hidden,
            World.client_for(world.a.users["admin"]),
            world.b.tenant,
            victim_obj,
            s.url_for(hidden, victim_obj),
            "meta",
            victim_client=World.client_for(world.b.users["admin"]),
            expect_ok=True,
        )


def test_f2_a_visible_count_that_disagrees_with_the_list_is_flagged(
    paged: None, world: World
) -> None:
    endpoint = paged_widget_endpoint("paged-widget", "list", visible_count=lambda tenant: 0)
    s.seed(endpoint, world.b.tenant)
    with pytest.raises(AssertionError, match="victim's own list shows .* expects 0"):
        _differential(world, endpoint)


def test_f2_the_positive_control_passes_for_a_filtered_list_that_shows_its_seed(
    paged: None, world: World
) -> None:
    from tests.testapp.models import Widget

    endpoint = paged_widget_endpoint(
        "filtered-widget",
        "list",
        visible_count=lambda tenant: (
            Widget.objects.all_tenants()
            .filter(tenant_id=tenant.pk)
            .exclude(name__startswith="hidden-")
            .count()
        ),
    )
    s.seed(endpoint, world.b.tenant)
    _differential(world, endpoint)


def test_f2_the_full_member_scenario_runs_the_positive_control(paged: None, world: World) -> None:
    endpoint = paged_widget_endpoint(
        "filtered-widget",
        "list",
        seed=lambda tenant: Widget.objects.create(name=f"hidden-{tenant.slug}-y"),
    )
    with pytest.raises(AssertionError):
        run_member_scenarios(endpoint, world, world.a, world.b)


# ---- F4: the reason phrase is compared ----------------------------------------------------------


def test_f4_a_count_in_the_reason_phrase_is_flagged(
    plain: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_harness_meta import _differential as plain_differential

    original = testapi.WidgetViewSet.list

    def reason(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        response = original(self, request, *a, **kw)
        response.reason_phrase = f"OK {Widget.objects.all_tenants().count()}"
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", reason)
    with pytest.raises(AssertionError, match=r"differential leak.*reason"):
        plain_differential(world)


# ---- F5: meta-test gaps (HEAD only, behind a query parameter) -----------------------------------


def test_f5_a_leak_on_head_only_is_flagged(
    plain: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_harness_meta import _differential as plain_differential

    original = testapi.WidgetViewSet.list

    def head_only(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        response = original(self, request, *a, **kw)
        if request.method == "HEAD":
            response["X-Total"] = str(Widget.objects.all_tenants().count())
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", head_only)
    with pytest.raises(AssertionError, match=r"differential leak.*x-total"):
        plain_differential(world)


def test_f5_a_leak_behind_a_query_parameter_is_flagged(
    plain: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_harness_meta import _differential as plain_differential

    original = testapi.WidgetViewSet.list

    def only_when_ordered(self: Any, request: Any, *a: Any, **kw: Any) -> Any:
        response = original(self, request, *a, **kw)
        if "ordering" in request.query_params:
            response["X-Total"] = str(Widget.objects.all_tenants().count())
        return response

    monkeypatch.setattr(testapi.WidgetViewSet, "list", only_when_ordered)
    with pytest.raises(AssertionError, match=r"differential leak.*x-total"):
        plain_differential(world)


# ---- foreign keys: refused, and not an existence oracle ----------------------------------------


def test_a_view_that_accepts_another_tenants_related_row_is_flagged(
    paged: None, world: World
) -> None:
    endpoint = part_endpoint("leaky-part", "list")
    with pytest.raises(AssertionError, match="raised TenantMismatch"):
        run_member_scenarios(endpoint, world, world.a, world.b)


def test_a_view_that_answers_differently_for_foreign_and_missing_ids_is_flagged(
    paged: None, world: World
) -> None:
    endpoint = part_endpoint("oracle-part", "list")
    with pytest.raises(AssertionError, match="reveals which ids exist"):
        run_member_scenarios(endpoint, world, world.a, world.b)


def test_the_positive_control_uses_the_own_tenant_body(paged: None, world: World) -> None:
    """`payload` may name rows the caller cannot use (a body for the cross-tenant attacks);
    the own-tenant create and update controls use `own_payload` instead."""
    good = part_endpoint("part", "list")
    endpoint = Endpoint(
        url_name=good.url_name,
        kind="list",
        model=good.model,
        seed=good.seed,
        marker=good.marker,
        payload=lambda obj: {},  # never valid
        own_payload=good.own_payload,
        also_snapshot=good.also_snapshot,
    )
    own = s.seed(endpoint, world.a.tenant)
    client = World.client_for(world.a.users["admin"])
    s.assert_can_create_own(endpoint, client, own, world.a.tenant, s.url_for(endpoint, own), "meta")
    broken = Endpoint(
        url_name=good.url_name,
        kind="list",
        model=good.model,
        seed=good.seed,
        marker=good.marker,
        payload=lambda obj: {},
    )
    with pytest.raises(AssertionError, match="own-tenant create expected 201, got 400"):
        s.assert_can_create_own(broken, client, own, world.a.tenant, s.url_for(broken, own), "meta")


# ---- registry contract -------------------------------------------------------------------------


def test_registry_contract_for_the_new_fields() -> None:
    base = paged_widget_endpoint("paged-widget", "list")
    common: dict[str, Any] = {
        "url_name": "x",
        "kind": "list",
        "model": base.model,
        "seed": base.seed,
        "marker": base.marker,
    }
    with pytest.raises(ValueError, match="not_deletable_reason"):
        Endpoint(**common, deletable=False)
    with pytest.raises(ValueError, match="go together"):
        Endpoint(**common, foreign_fk_payload=lambda o: {})
    with pytest.raises(ValueError, match="go together"):
        Endpoint(**common, page_size_param="page_size")
    assert Endpoint(**common).own_body(None) == {}


def test_a_detail_route_that_can_be_deleted_cannot_claim_to_be_read_only_of_delete(
    paged: None, world: World
) -> None:
    detail = paged_widget_endpoint(
        "paged-widget",
        "detail",
        deletable=False,
        not_deletable_reason="claimed, but the route does delete",
    )
    with pytest.raises(AssertionError, match="DELETE must be refused with 405"):
        run_member_scenarios(detail, world, world.a, world.b)
