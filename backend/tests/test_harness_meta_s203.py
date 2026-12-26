"""S2-03 meta-tests for the harness gates closed by this task (S2-13 review F1 to F5).

F1  threshold leaks at a page boundary; F2  the seeded row must be visible in the victim's own
list; F3/F4  nothing normalised, reason phrase compared (test_harness_meta.py); F5  meta-test gaps
(a HEAD-only leak, a leak behind a query parameter). Plus the contract added for foreign keys,
resources without delete, and the own-tenant positive-control body. S2-24 adds the follow-ups of
the S2-03 review: R-H1 (every list declares its pagination), H3 (a `>=` threshold, seen only at
page size T+1) and H4 (the positive control compares `count` with the rows listed). S2-32 adds the
follow-up of the S2-24 review: the declared `page_size_param` must be the one the view reads.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from tests.harness import scenarios as s
from tests.harness.registry import Endpoint
from tests.harness.scenarios import run_all_scenarios, run_member_scenarios
from tests.harness.world import World
from tests.testapp import api as testapi
from tests.testapp.harness_registry import (
    UNPAGINATED,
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


def test_h3_an_at_least_threshold_is_flagged_only_by_page_size_total_plus_one(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mirror of the `>` leak above: this one protects page size T+1 by behaviour."""
    endpoint = paged_widget_endpoint("boundary-at-least-widget", "list")
    both_sizes = s.boundary_sizes
    monkeypatch.setattr(s, "boundary_sizes", lambda endpoint: both_sizes(endpoint)[:1])
    _differential(world, endpoint)  # page size T alone does not see it
    monkeypatch.undo()
    with pytest.raises(AssertionError, match=r"differential leak.*x-full"):
        _differential(world, endpoint)


def test_s2_32_a_page_size_param_the_view_does_not_read_is_flagged(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = paged_widget_endpoint("boundary-widget", "list", page_size_param="per_page")
    # Without the proof the boundary requests all get the default page, and the leak passes:
    monkeypatch.setattr(s, "assert_page_size_param_is_read", lambda *a, **k: None)
    _differential(world, wrong)
    monkeypatch.undo()
    # With it the wrong name is refused, by the helper and by the full member scenario.
    message = r"per_page=\d+ and listed \d+ rows.*does not read the declared page_size_param"
    with pytest.raises(AssertionError, match=message):
        _differential(world, wrong)
    with pytest.raises(AssertionError, match=message):
        run_member_scenarios(wrong, world, world.a, world.b)


def test_s2_32_a_page_size_ignored_when_a_page_is_named_is_flagged(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The boundary requests name a page, so the proof must too (S2-32 review finding 1)."""
    original = testapi.WidgetPagination.get_page_size

    def only_without_page(self: Any, request: Any) -> Any:
        return self.page_size if "page" in request.query_params else original(self, request)

    monkeypatch.setattr(testapi.WidgetPagination, "get_page_size", only_without_page)
    endpoint = paged_widget_endpoint("boundary-widget", "list")
    with pytest.raises(AssertionError, match="does not read the declared page_size_param"):
        _differential(world, endpoint)


def test_s2_32_one_row_cannot_prove_the_page_size_param(paged: None, world: World) -> None:
    endpoint = paged_widget_endpoint("paged-widget", "list")
    victim_obj = s.seed(endpoint, world.b.tenant)
    client = World.client_for(world.b.users["admin"])
    url = s.url_for(endpoint, victim_obj)
    with pytest.raises(AssertionError, match="Seed at least two rows"):
        s.assert_page_size_param_is_read(endpoint, client, url, 1, "meta")


def test_f1_the_boundary_sizes_are_the_total_and_one_more(paged: None, world: World) -> None:
    endpoint = paged_widget_endpoint("paged-widget", "list")
    s.seed(endpoint, world.a.tenant)
    total = s.all_tenant_rows(endpoint)
    assert s.boundary_sizes(endpoint) == [total, total + 1]
    unpaged = Endpoint(
        url_name="x",
        kind="list",
        model=endpoint.model,
        seed=endpoint.seed,
        marker=endpoint.marker,
        unpaginated_reason=UNPAGINATED,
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


def test_h4_a_row_that_is_counted_but_not_listed_fails_the_positive_control(
    paged: None, world: World
) -> None:
    """`count` rises by one as expected, so reading `count` alone would accept this view."""
    hidden = paged_widget_endpoint(
        "counted-not-listed-widget",
        "list",
        seed=lambda tenant: Widget.objects.create(name=f"hidden-{tenant.slug}-{uuid4().hex}"),
    )
    with pytest.raises(AssertionError, match="says count=1 but shows 0 rows"):
        _differential(world, hidden)


def test_h4_the_row_count_reader() -> None:
    from django.http import JsonResponse

    def read(data: Any) -> int:
        return s.visible_in_list(JsonResponse(data, safe=False), "meta")

    assert read([{"id": 1}]) == 1
    assert read({"results": [{"id": 1}]}) == 1  # cursor pagination has no count
    assert read({"count": 1, "results": [{"id": 1}]}) == 1
    for count in (0, 2, None, "1"):
        with pytest.raises(AssertionError, match="shows 1 rows"):
            read({"count": count, "results": [{"id": 1}]})
    with pytest.raises(AssertionError, match="cannot read a row count"):
        read({"count": 1})  # a total with no rows proves nothing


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
        no_foreign_keys_reason="meta-test of the own body only",
        own_payload=good.own_payload,
        also_snapshot=good.also_snapshot,
        unpaginated_reason=UNPAGINATED,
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
        no_foreign_keys_reason="meta-test of the own body only",
        unpaginated_reason=UNPAGINATED,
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
    assert Endpoint(**common, unpaginated_reason=UNPAGINATED).own_body(None) == {}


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


# ---- S2-03 security review H1: pagination must be declared -------------------------------------


def test_rh1_a_list_must_declare_page_size_param_or_a_written_reason() -> None:
    base = paged_widget_endpoint("paged-widget", "list")
    common: dict[str, Any] = {
        "url_name": "x",
        "model": base.model,
        "seed": base.seed,
        "marker": base.marker,
    }
    paged_options: dict[str, Any] = {"page_size_param": "page_size", "max_page_size": 100}
    exactly_one = "exactly one of page_size_param"
    with pytest.raises(ValueError, match=exactly_one):
        Endpoint(**common, kind="list")
    with pytest.raises(ValueError, match=exactly_one):
        Endpoint(**common, kind="list", unpaginated_reason="   ")
    with pytest.raises(ValueError, match=exactly_one):
        Endpoint(**common, kind="list", unpaginated_reason=UNPAGINATED, **paged_options)
    for blank in ("", "   "):
        with pytest.raises(ValueError, match="page_size_param must not be blank"):
            Endpoint(**common, kind="list", page_size_param=blank, max_page_size=100)
    assert Endpoint(**common, kind="list", unpaginated_reason=UNPAGINATED)
    assert Endpoint(**common, kind="list", **paged_options)
    # A detail route has nothing to declare, and a stray declaration is refused.
    assert Endpoint(**common, kind="detail")
    with pytest.raises(ValueError, match="for list routes only"):
        Endpoint(**common, kind="detail", unpaginated_reason=UNPAGINATED)
    with pytest.raises(ValueError, match="for list routes only"):
        Endpoint(**common, kind="detail", **paged_options)


def test_h1_a_paginated_list_that_claims_to_be_unpaginated_fails(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    undeclared = paged_widget_endpoint(
        "boundary-widget",
        "list",
        page_size_param=None,
        max_page_size=None,
        unpaginated_reason="claimed, but the view paginates",
    )
    # Without the shape check the wrong claim skips the boundary check, and the leak passes:
    monkeypatch.setattr(s, "assert_pagination_declared", lambda *a, **k: None)
    _differential(world, undeclared)
    monkeypatch.undo()
    # With it the claim is refused.
    with pytest.raises(AssertionError, match="registered without page_size_param"):
        _differential(world, undeclared)
    # and a declared one still catches the boundary leak
    declared = paged_widget_endpoint("boundary-widget", "list")
    with pytest.raises(AssertionError, match="differential leak"):
        _differential(world, declared)


def test_h1_an_unpaginated_list_with_a_reason_passes(plain: None, world: World) -> None:
    from tests.test_harness_meta import _differential as plain_differential

    plain_differential(world)


def test_h1_the_pagination_shape_detector() -> None:
    from django.http import HttpResponse, JsonResponse

    assert s.looks_paginated(JsonResponse({"count": 0, "results": []}))
    assert s.looks_paginated(JsonResponse({"next": None}, status=200))
    linked = JsonResponse([], safe=False)
    linked["Link"] = '<http://x/?page=2>; rel="next"'
    assert s.looks_paginated(linked)
    assert not s.looks_paginated(JsonResponse([{"id": 1}], safe=False))
    assert not s.looks_paginated(HttpResponse("not json"))
    assert not s.looks_paginated(JsonResponse({"count": 1}, status=403))


# ---- S2-03 security review H2: foreign keys are not opt-in --------------------------------------


def test_h2_a_model_with_a_foreign_key_cannot_be_registered_without_the_payloads() -> None:
    good = part_endpoint("part", "list")
    common: dict[str, Any] = {
        "url_name": "x",
        "kind": "list",
        "model": good.model,
        "seed": good.seed,
        "marker": good.marker,
    }
    with pytest.raises(ValueError, match="foreign keys to tenant-owned models"):
        Endpoint(**common)
    common["unpaginated_reason"] = UNPAGINATED
    assert Endpoint(**common, no_foreign_keys_reason="the foreign key is server-assigned")
    with pytest.raises(ValueError, match="go together"):
        Endpoint(**common, foreign_fk_payload=lambda o: {})


def test_h2_an_unscoped_related_queryset_fails_the_list_and_the_detail_routes(
    paged: None, world: World
) -> None:
    for kind in ("list", "detail"):
        endpoint = part_endpoint("leaky-part", kind)
        with pytest.raises(AssertionError, match="raised TenantMismatch|not in"):
            run_member_scenarios(endpoint, world, world.a, world.b)


def test_h2_the_oracle_is_flagged_on_update_too(paged: None, world: World) -> None:
    endpoint = part_endpoint("oracle-part", "detail")
    with pytest.raises(AssertionError, match="differently from an id that exists nowhere"):
        run_member_scenarios(endpoint, world, world.a, world.b)


def test_h2_tenant_injection_is_tried_with_an_otherwise_valid_body(
    paged: None, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A strict serializer that refuses the body for ANOTHER reason is flagged: the tenant key
    was never evaluated. Here a view that always answers 400 with an unrelated message."""
    from rest_framework.response import Response

    original = testapi.PartViewSet.create

    def always_unrelated_400(self: Any, request: Any, *a: Any, **kw: Any) -> Response:
        if "tenant" in request.data:
            return Response({"code": "invalid_request", "detail": "nope"}, status=400)
        return original(self, request, *a, **kw)

    monkeypatch.setattr(testapi.PartViewSet, "create", always_unrelated_400)
    endpoint = part_endpoint("part", "list")
    with pytest.raises(AssertionError, match="refused for another reason"):
        run_member_scenarios(endpoint, world, world.a, world.b)


def test_h2_a_lenient_serializer_that_ignores_the_tenant_key_passes(
    paged: None, world: World
) -> None:
    from tests.harness import scenarios as sc

    endpoint = part_endpoint("part", "list")
    victim = sc.seed(endpoint, world.b.tenant)
    sc.assert_cannot_create_in_other_tenant(
        endpoint,
        World.client_for(world.a.users["admin"]),
        victim,
        world.a.tenant,
        sc.url_for(endpoint, victim),
        "meta",
    )
