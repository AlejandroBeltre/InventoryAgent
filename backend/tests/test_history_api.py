"""S2-04: sales, purchases, stock counts, stock adjustments and stockout periods (FR-B2, FR-B4,
FR-B5, FR-G1).

The cross-tenant scenarios for every route live in tests/test_cross_tenant_endpoints.py (the
production registry). This file tests behaviour: roles, the location rule, strict types and
grammars, validation, uniqueness, pagination, search, ordering, filters, audit events and both
languages.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

import pytest
from accounts.roles import Role
from audit.models import AuditEvent
from catalog.models import Item, Location, SupplierPart
from catalog.views import CatalogViewSet
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from history.serializers import StockRecordSerializer
from rest_framework.response import Response
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.endpoints import REGISTRY
from tests.harness.routes import enumerate_routes
from tests.harness.world import Side, World

ES: Any = {"HTTP_ACCEPT_LANGUAGE": "es"}
KINDS = ["sale", "purchase", "stockrecord", "stockadjustment", "stockoutperiod"]
PREFIX = {
    "sale": "sales",
    "purchase": "purchases",
    "stockrecord": "stock-records",
    "stockadjustment": "stock-adjustments",
    "stockoutperiod": "stockout-periods",
}
MODELS: dict[str, Any] = {
    "sale": Sale,
    "purchase": Purchase,
    "stockrecord": StockRecord,
    "stockadjustment": StockAdjustment,
    "stockoutperiod": StockoutPeriod,
}
# The date field each kind's date_from/date_to filter works on, and a field a body must carry.
DATE_FIELD = {
    "sale": "date",
    "purchase": "ordered_date",
    "stockrecord": "as_of_date",
    "stockadjustment": "date",
    "stockoutperiod": "start_date",
}
# The (tenant, date, id) index behind each list (S2-23).
DATE_INDEX = {
    "sale": "sale_date_idx",
    "purchase": "purchase_date_idx",
    "stockrecord": "stockrecord_date_idx",
    "stockadjustment": "stockadjustment_date_idx",
    "stockoutperiod": "stockout_start_date_idx",
}


def day(days_ago: int = 5) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def url(kind: str, pk: int | None = None) -> str:
    name = f"history:{kind}-list" if pk is None else f"history:{kind}-detail"
    return reverse(name, kwargs=None if pk is None else {"pk": pk})


def client(side: Side, role: str = "admin") -> APIClient:
    return World.client_for(side.users[role])


def body(response: Any) -> Any:
    assert isinstance(response, Response)
    data: Any = json.loads(response.content)
    return data


def events(tenant: Tenant, event_type: str | None = None) -> list[AuditEvent]:
    with tenant_context(tenant):
        rows = AuditEvent.objects.all()
        if event_type is not None:
            rows = rows.filter(event_type=event_type)
        return list(rows.order_by("id"))


def event_count(tenant: Tenant) -> int:
    return len(events(tenant))


def mk_item(tenant: Tenant, sku: str) -> Item:
    with tenant_context(tenant):
        item: Item = Item.objects.create(sku=sku, name=f"name-{sku}", stock_unit="unit")
        return item


def mk_location(tenant: Tenant, code: str) -> Location:
    with tenant_context(tenant):
        location: Location = Location.objects.create(code=code, name=f"loc-{code}")
        return location


def part_for(side: Side) -> SupplierPart:
    assert side.supplier is not None and side.item is not None
    with tenant_context(side.tenant):
        part, _ = SupplierPart.objects.get_or_create(
            supplier=side.supplier,
            item=side.item,
            defaults={"pack_unit": "box", "lead_time_days": 7, "unit_cost": "1.5000"},
        )
        result: SupplierPart = part
        return result


def good(kind: str, side: Side, **overrides: Any) -> dict[str, Any]:
    """A valid create body for `kind` in `side`, naming an explicit location."""
    assert side.item is not None and side.location is not None and side.supplier is not None
    item, location = side.item.pk, side.location.pk
    bodies: dict[str, dict[str, Any]] = {
        "sale": {
            "date": day(),
            "item": item,
            "location": location,
            "quantity": 3,
            "unit_price": "2.5000",
        },
        "purchase": {
            "supplier": side.supplier.pk,
            "item": item,
            "location": location,
            "ordered_date": day(10),
            "received_date": day(4),
            "quantity": 8,
            "unit_cost": "1.2500",
        },
        "stockrecord": {
            "as_of_date": day(),
            "item": item,
            "location": location,
            "on_hand": 12,
            "source": "count",
            "is_stockout": False,
        },
        "stockadjustment": {
            "date": day(),
            "item": item,
            "location": location,
            "delta": -2,
            "reason": "damage",
            "note": "dropped",
        },
        "stockoutperiod": {
            "item": item,
            "location": location,
            "start_date": day(9),
            "end_date": day(6),
        },
    }
    return {**bodies[kind], **overrides}


def create(kind: str, side: Side, **overrides: Any) -> dict[str, Any]:
    response = client(side).post(url(kind), good(kind, side, **overrides), format="json")
    assert response.status_code == 201, body(response)
    data: dict[str, Any] = body(response)
    return data


def errors_of(response: Any) -> dict[str, Any]:
    data = body(response)
    assert response.status_code == 400, data
    assert data["code"] == "invalid_request"
    errors: dict[str, Any] = data["errors"]
    return errors


# ---- permissions and routing ------------------------------------------------------------------


def test_every_history_route_needs_a_role_permission_and_has_no_delete() -> None:
    from django.test import RequestFactory
    from rest_framework.request import Request
    from tenants.api import TenantContextMixin

    seen = 0
    for route in enumerate_routes("config.urls"):
        view_class: Any = getattr(route.callback, "cls", None)
        if route.name is None or not route.name.startswith("history:"):
            continue
        seen += 1
        assert issubclass(view_class, TenantContextMixin), route.name
        assert issubclass(view_class, CatalogViewSet), route.name
        assert [p.__name__ for p in view_class.permission_classes] == ["Can_view"], route.name
        assert not hasattr(view_class, "destroy"), route.name
        for method, expected in (
            ("GET", "Can_view"),
            ("HEAD", "Can_view"),
            ("OPTIONS", "Can_view"),
            ("POST", "Can_edit_data"),
            ("PUT", "Can_edit_data"),
            ("PATCH", "Can_edit_data"),
            ("DELETE", "Can_edit_data"),
        ):
            view = view_class()
            view.request = Request(RequestFactory().generic(method, "/"))
            assert [type(p).__name__ for p in view.get_permissions()] == [expected], (
                route.name,
                method,
            )
    assert seen == 11  # list and detail for each of the five resources, and the stock overview


def test_permission_instances_are_built_once_and_shared() -> None:
    from django.test import RequestFactory
    from rest_framework.request import Request

    view_class: Any = reverse_view("history:sale-list")
    first, second = view_class(), view_class()
    for view in (first, second):
        view.request = Request(RequestFactory().generic("GET", "/"))
    assert first.get_permissions()[0] is second.get_permissions()[0]


def reverse_view(name: str) -> Any:
    for route in enumerate_routes("config.urls"):
        if route.name == name:
            return route.callback.cls  # type: ignore[attr-defined]
    raise AssertionError(name)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("role", [r.value for r in Role])
def test_roles(world: World, kind: str, role: str) -> None:
    can_write = role in ("admin", "buyer")
    row = create(kind, world.a)
    c = client(world.a, role)
    assert c.get(url(kind)).status_code == 200
    assert c.get(url(kind, row["id"])).status_code == 200
    created_body = good(kind, world.a)
    if kind == "stockrecord":
        created_body["as_of_date"] = day(30)
    if kind == "stockoutperiod":
        created_body["start_date"] = day(40)
        created_body["end_date"] = day(39)
    created = c.post(url(kind), created_body, format="json")
    patched = c.patch(url(kind, row["id"]), {"item": world.a.item.pk}, format="json")  # type: ignore[union-attr]
    assert (created.status_code, patched.status_code) == ((201, 200) if can_write else (403, 403))


@pytest.mark.parametrize("kind", KINDS)
def test_delete_is_not_routed_for_any_history_row(world: World, kind: str) -> None:
    row = create(kind, world.a)
    before = event_count(world.a.tenant)
    assert client(world.a).delete(url(kind, row["id"])).status_code == 405
    assert client(world.a, "viewer").delete(url(kind, row["id"])).status_code == 403
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert MODELS[kind].objects.filter(pk=row["id"]).exists()


@pytest.mark.parametrize("kind", KINDS)
def test_anonymous_and_outsiders_are_refused_on_every_method(world: World, kind: str) -> None:
    for caller in (APIClient(), World.client_for(world.no_membership)):
        for method in ("get", "post", "put", "patch", "delete"):
            response = getattr(caller, method)(url(kind), {}, format="json")
            assert response.status_code in (401, 403), (kind, method)


def test_a_viewer_cannot_write_even_with_a_bad_body(world: World) -> None:
    before = event_count(world.a.tenant)
    response = client(world.a, "viewer").post(url("sale"), {"quantity": -1}, format="json")
    assert response.status_code == 403 and set(body(response)) == {"code", "detail"}
    assert event_count(world.a.tenant) == before


# ---- create, response shape, audit ------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_create_returns_201_embeds_names_and_records_one_audit_event(
    world: World, kind: str
) -> None:
    before = event_count(world.a.tenant)
    data = create(kind, world.a)
    assert data["item_sku"] == "SKU-a" and data["item_name"] == "item-a"
    assert data["location_code"] == "MAIN"
    assert "use_default_location" not in data and "tenant" not in data
    if kind == "purchase":
        assert data["supplier_name"] == "supplier-a"
    created = events(world.a.tenant, f"{kind}.created")
    assert event_count(world.a.tenant) == before + 1 and len(created) == 1
    event = created[0]
    assert event.actor_id == world.a.users["admin"].pk
    assert event.target_model == f"history.{MODELS[kind].__name__}"
    assert event.target_id == str(data["id"])
    assert "tenant_id" not in event.payload["after"]
    assert events(world.b.tenant, f"{kind}.created") == []


def test_money_and_nullable_fields_are_returned_as_documented(world: World) -> None:
    sale = create("sale", world.a, unit_price=None)
    assert sale["unit_price"] is None
    assert create("sale", world.a, unit_price="12")["unit_price"] == "12.0000"
    purchase = create("purchase", world.a, received_date=None)
    assert purchase["received_date"] is None and purchase["supplier_part"] is None
    period = create("stockoutperiod", world.a, end_date=None)
    assert period["end_date"] is None


def test_defaults_for_optional_fields(world: World) -> None:
    sent = good("stockrecord", world.a)
    del sent["source"], sent["is_stockout"]
    response = client(world.a).post(url("stockrecord"), sent, format="json")
    assert response.status_code == 201
    assert body(response)["source"] == "count" and body(response)["is_stockout"] is False
    adj = good("stockadjustment", world.a)
    del adj["note"]
    response = client(world.a).post(url("stockadjustment"), adj, format="json")
    assert response.status_code == 201 and body(response)["note"] == ""


@pytest.mark.parametrize("kind", KINDS)
def test_the_tenant_comes_from_the_caller_never_from_the_body(world: World, kind: str) -> None:
    before = event_count(world.a.tenant)
    response = client(world.a).post(
        url(kind), {**good(kind, world.a), "tenant": world.b.tenant.pk}, format="json"
    )
    assert errors_of(response)["tenant"][0]["code"] == "unknown_field"
    assert event_count(world.a.tenant) == before
    with tenant_context(world.b.tenant):
        assert MODELS[kind].objects.count() == (1 if kind == "sale" else 0)


# ---- the location rule (FR-B5) ----------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_missing_location_without_the_flag_is_a_400_and_never_defaulted(
    world: World, kind: str
) -> None:
    sent = good(kind, world.a)
    del sent["location"]
    before = event_count(world.a.tenant)
    for extra in ({}, {"use_default_location": False}):
        response = client(world.a).post(url(kind), {**sent, **extra}, format="json")
        assert errors_of(response)["location"][0]["code"] == "location_required"
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert MODELS[kind].objects.count() == (1 if kind == "sale" else 0)  # the world's sale


@pytest.mark.parametrize("kind", KINDS)
def test_the_explicit_flag_applies_the_default_location(world: World, kind: str) -> None:
    other = mk_location(world.a.tenant, "OTHER")
    sent = good(kind, world.a)
    del sent["location"]
    response = client(world.a).post(
        url(kind), {**sent, "use_default_location": True}, format="json"
    )
    assert response.status_code == 201, body(response)
    data = body(response)
    assert data["location"] == world.a.location.pk and data["location_code"] == "MAIN"  # type: ignore[union-attr]
    assert data["location"] != other.pk
    event = events(world.a.tenant, f"{kind}.created")[0]
    assert event.payload["after"]["location_id"] == world.a.location.pk  # type: ignore[union-attr]


@pytest.mark.parametrize("kind", KINDS)
def test_a_location_together_with_the_flag_is_a_contradiction(world: World, kind: str) -> None:
    response = client(world.a).post(
        url(kind), {**good(kind, world.a), "use_default_location": True}, format="json"
    )
    assert errors_of(response)["location"][0]["code"] == "location_conflict"


@pytest.mark.parametrize("flag", ["true", "yes", 1, 0, "false", None, [True], 1.0])
def test_the_flag_must_be_the_exact_json_boolean(world: World, flag: Any) -> None:
    sent = good("sale", world.a)
    del sent["location"]
    response = client(world.a).post(
        url("sale"), {**sent, "use_default_location": flag}, format="json"
    )
    assert errors_of(response)["use_default_location"]


def test_no_default_location_is_a_clear_400(world: World) -> None:
    with tenant_context(world.a.tenant):
        Location.objects.filter(is_default=True).update(is_default=False)
    sent = good("sale", world.a)
    del sent["location"]
    before = event_count(world.a.tenant)
    response = client(world.a).post(
        url("sale"), {**sent, "use_default_location": True}, format="json"
    )
    assert errors_of(response)["use_default_location"][0]["code"] == "no_default_location"
    assert event_count(world.a.tenant) == before


def test_updates_never_default_a_location(world: World) -> None:
    row = create("sale", world.a)
    c = client(world.a)
    response = c.patch(url("sale", row["id"]), {"use_default_location": True}, format="json")
    assert errors_of(response)["use_default_location"][0]["code"] == "create_only"
    # A PATCH that omits the location keeps it; a PUT must name it.
    assert c.patch(url("sale", row["id"]), {"quantity": 9}, format="json").status_code == 200
    full = good("sale", world.a)
    del full["location"]
    response = c.put(url("sale", row["id"]), full, format="json")
    assert errors_of(response)["location"][0]["code"] == "location_required"
    other = mk_location(world.a.tenant, "OTHER")
    moved = c.patch(url("sale", row["id"]), {"location": other.pk}, format="json")
    assert moved.status_code == 200 and body(moved)["location_code"] == "OTHER"
    assert c.patch(url("sale", row["id"]), {"location": None}, format="json").status_code == 400


# ---- strict types and grammars ----------------------------------------------------------------

BAD_DATES: list[Any] = [
    "2026-1-1",
    "2026-01-01T00:00:00",
    "2026-01-01 ",
    " 2026-01-01",
    "2026-01-01\n",
    "20260101",
    "2026/01/01",
    "01-01-2026",
    "٢٠٢٦-٠١-٠١",
    "2026-02-30",
    "2026-13-01",
    "0000-01-01",
    "",
    20260101,
    1.5,
    True,
    ["2026-01-01"],
    None,
]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("bad", BAD_DATES)
def test_date_grammar_is_strict(world: World, kind: str, bad: Any) -> None:
    field = DATE_FIELD[kind] if kind != "stockoutperiod" else "start_date"
    before = event_count(world.a.tenant)
    response = client(world.a).post(url(kind), good(kind, world.a, **{field: bad}), format="json")
    assert errors_of(response)[field][0]["code"] in ("invalid", "null")
    assert event_count(world.a.tenant) == before


@pytest.mark.parametrize("kind", KINDS)
def test_dates_outside_the_plausible_range_are_refused_and_the_edges_accepted(
    world: World, kind: str
) -> None:
    field = DATE_FIELD[kind]
    # What already happened may be dated tomorrow at the latest (S2-38).
    ahead = 365 if kind == "purchase" else 1
    for bad in ("1899-12-31", day(-ahead - 1), "9999-12-31"):
        sent = good(kind, world.a, **{field: bad})
        if kind == "purchase":
            sent["received_date"] = None
        if kind == "stockoutperiod":
            sent["end_date"] = None
        response = client(world.a).post(url(kind), sent, format="json")
        assert errors_of(response)[field][0]["code"] == "out_of_range"
    edge_min = good(kind, world.a, **{field: "1900-01-01"})
    edge_max = good(kind, world.a, **{field: day(-ahead)})
    for sent in (edge_min, edge_max):
        if kind == "purchase":
            sent["received_date"] = None
        if kind == "stockoutperiod":
            sent["end_date"] = None
        response = client(world.a).post(url(kind), sent, format="json")
        assert response.status_code == 201
    moved = client(world.a).patch(
        url(kind, body(response)["id"]), {field: day(-ahead - 1)}, format="json"
    )
    assert errors_of(moved)[field][0]["code"] == "out_of_range"
    assert day(-ahead) in errors_of(moved)[field][0]["message"]


@pytest.mark.parametrize(
    ("kind", "field", "ahead"),
    [("purchase", "received_date", 1), ("stockoutperiod", "end_date", 365)],
)
def test_the_last_received_date_and_the_last_stockout_end(
    world: World, kind: str, field: str, ahead: int
) -> None:
    """Goods are received tomorrow at the latest (S2-38); an expected end may lie ahead."""
    late = client(world.a).post(
        url(kind), good(kind, world.a, **{field: day(-ahead - 1)}), format="json"
    )
    assert errors_of(late)[field][0]["code"] == "out_of_range"
    assert create(kind, world.a, **{field: day(-ahead)})[field] == day(-ahead)


def test_a_record_stored_with_a_later_date_can_still_be_corrected(world: World) -> None:
    """Rows saved before S2-38 may lie further ahead. Only a date that is sent is checked."""
    row = create("sale", world.a)
    with tenant_context(world.a.tenant):
        Sale.objects.filter(pk=row["id"]).update(date=day(-30))
    target = url("sale", row["id"])
    assert client(world.a).patch(target, {"quantity": 4}, format="json").status_code == 200
    assert client(world.a).patch(target, {"date": day(1)}, format="json").status_code == 200


@pytest.mark.parametrize("field", ["unit_price"])
@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ("-1", "min_value"),
        ("-0.0001", "min_value"),
        ("-0", "negative_zero"),
        ("-0.00", "negative_zero"),
        (1.5, "float_not_allowed"),
        (True, "float_not_allowed"),
        (" 1", "invalid"),
        ("1 ", "invalid"),
        ("+1", "invalid"),
        ("1e3", "invalid"),
        ("NaN", "invalid"),
        ("Infinity", "invalid"),
        ("1,5", "invalid"),
        ("", "invalid"),
        ("١٢", "invalid"),
        ("1.23456", "max_decimal_places"),
        ("100000000000.0000", "max_digits"),
        (["1"], "invalid"),
    ],
)
def test_money_is_a_strict_decimal_string(world: World, field: str, bad: Any, code: str) -> None:
    response = client(world.a).post(
        url("sale"), good("sale", world.a, **{field: bad}), format="json"
    )
    assert errors_of(response)[field][0]["code"] == code


@pytest.mark.parametrize("empty", ["", " ", "  "])
def test_an_empty_string_is_never_read_as_null(world: World, empty: str) -> None:
    """DRF turns "" into null for nullable decimals and related fields; here it is refused."""
    cases = [
        ("sale", "unit_price"),
        ("purchase", "received_date"),
        ("purchase", "supplier_part"),
        ("stockoutperiod", "end_date"),
    ]
    for kind, field in cases:
        response = client(world.a).post(
            url(kind), good(kind, world.a, **{field: empty}), format="json"
        )
        assert errors_of(response)[field], (kind, field)
        row = create(kind, world.a, **{field: None})
        patched = client(world.a).patch(url(kind, row["id"]), {field: empty}, format="json")
        assert errors_of(patched)[field], (kind, field)


def test_unit_cost_of_a_purchase_is_required_and_strict(world: World) -> None:
    sent = good("purchase", world.a)
    del sent["unit_cost"]
    assert errors_of(client(world.a).post(url("purchase"), sent, format="json"))["unit_cost"]
    for bad in ("-1", 2.5, " 3"):
        response = client(world.a).post(
            url("purchase"), good("purchase", world.a, unit_cost=bad), format="json"
        )
        assert errors_of(response)["unit_cost"]
    assert (
        client(world.a)
        .post(url("purchase"), good("purchase", world.a, unit_cost="0"), format="json")
        .status_code
        == 201
    )


@pytest.mark.parametrize(
    ("kind", "field", "bad", "code"),
    [
        ("sale", "quantity", 0, "min_value"),
        ("sale", "quantity", -1, "min_value"),
        ("sale", "quantity", None, "null"),
        ("purchase", "quantity", 0, "min_value"),
        ("stockrecord", "on_hand", -1, "min_value"),
        ("stockrecord", "source", "other", "invalid_choice"),
        ("stockrecord", "source", 1, "invalid_choice"),
        ("stockrecord", "source", "COUNT", "invalid_choice"),
        ("stockrecord", "source", None, "null"),
        ("stockrecord", "is_stockout", "yes", "invalid"),
        ("stockrecord", "is_stockout", 1, "invalid"),
        ("stockadjustment", "delta", 0, "zero_delta"),
        ("stockadjustment", "reason", "theft", "invalid_choice"),
        ("stockadjustment", "reason", "Damage", "invalid_choice"),
        ("stockadjustment", "reason", ["damage"], "invalid_choice"),
        ("stockadjustment", "note", "x" * 501, "max_length"),
        ("stockadjustment", "note", " x", "whitespace"),
        ("stockadjustment", "note", 5, "invalid_type"),
        ("stockadjustment", "note", None, "null"),
        ("stockadjustment", "note", "a\nb", "control_characters"),
        ("stockadjustment", "note", "a\u202eb", "control_characters"),
        ("stockadjustment", "note", "a\x00b", "null_characters_not_allowed"),
        ("stockoutperiod", "surprise", 1, "unknown_field"),
        ("sale", "id", 99, None),
    ],
)
def test_field_validation_errors(
    world: World, kind: str, field: str, bad: Any, code: str | None
) -> None:
    before = event_count(world.a.tenant)
    response = client(world.a).post(url(kind), good(kind, world.a, **{field: bad}), format="json")
    if code is None:  # a read-only field echoed back is ignored, as DRF does
        assert response.status_code == 201 and body(response)["id"] != 99
        return
    assert errors_of(response)[field][0]["code"] == code
    assert event_count(world.a.tenant) == before


def test_note_of_exactly_500_characters_and_an_empty_note_are_accepted(world: World) -> None:
    for note in ("x" * 500, ""):
        response = client(world.a).post(
            url("stockadjustment"), good("stockadjustment", world.a, note=note), format="json"
        )
        assert response.status_code == 201


# ---- related ids ------------------------------------------------------------------------------


def related_fields(kind: str) -> list[str]:
    return {
        "sale": ["item", "location"],
        "purchase": ["item", "location", "supplier", "supplier_part"],
        "stockrecord": ["item", "location"],
        "stockadjustment": ["item", "location"],
        "stockoutperiod": ["item", "location"],
    }[kind]


def foreign_value(world: World, field: str) -> int:
    b = world.b
    assert b.item is not None and b.supplier is not None and b.location is not None
    if field == "supplier_part":
        return part_for(b).pk
    return {"item": b.item.pk, "location": b.location.pk, "supplier": b.supplier.pk}[field]


@pytest.mark.parametrize("kind", KINDS)
def test_another_tenants_id_is_the_same_400_as_a_missing_id(world: World, kind: str) -> None:
    for field in related_fields(kind):
        extra = {"supplier_part": part_for(world.a).pk} if kind == "purchase" else {}
        foreign = client(world.a).post(
            url(kind),
            good(kind, world.a, **{**extra, field: foreign_value(world, field)}),
            format="json",
        )
        missing = client(world.a).post(
            url(kind), good(kind, world.a, **{**extra, field: 10**9}), format="json"
        )
        assert foreign.status_code == missing.status_code == 400
        assert foreign.content == missing.content, field
        assert errors_of(foreign)[field][0]["code"] == "does_not_exist"
        assert str(foreign_value(world, field)) not in foreign.content.decode()


@pytest.mark.parametrize("bad", ["1", 1.0, 1.5, True, False, "", [1], {"id": 1}, "١"])
def test_related_ids_must_be_exact_json_integers(world: World, bad: Any) -> None:
    for field in ("item", "location"):
        response = client(world.a).post(
            url("sale"), good("sale", world.a, **{field: bad}), format="json"
        )
        missing = client(world.a).post(
            url("sale"), good("sale", world.a, **{field: 10**9}), format="json"
        )
        assert response.content == missing.content


def test_required_and_null_related_ids(world: World) -> None:
    for field in ("item",):
        sent = good("sale", world.a)
        del sent[field]
        assert (
            errors_of(client(world.a).post(url("sale"), sent, format="json"))[field][0]["code"]
            == "required"
        )
        response = client(world.a).post(
            url("sale"), good("sale", world.a, **{field: None}), format="json"
        )
        assert errors_of(response)[field][0]["code"] == "null"


def test_the_ids_of_a_foreign_tenant_are_refused_on_update_too(world: World) -> None:
    row = create("sale", world.a)
    before = event_count(world.a.tenant)
    for field in ("item", "location"):
        for method in ("patch", "put"):
            sent = good("sale", world.a, **{field: foreign_value(world, field)})
            response = getattr(client(world.a), method)(url("sale", row["id"]), sent, format="json")
            assert errors_of(response)[field][0]["code"] == "does_not_exist"
    assert event_count(world.a.tenant) == before


# ---- purchase rules ---------------------------------------------------------------------------


def test_received_date_cannot_be_before_the_ordered_date(world: World) -> None:
    response = client(world.a).post(
        url("purchase"),
        good("purchase", world.a, ordered_date=day(5), received_date=day(6)),
        format="json",
    )
    assert errors_of(response)["received_date"][0]["code"] == "received_before_ordered"
    same = good("purchase", world.a, ordered_date=day(5), received_date=day(5))
    assert client(world.a).post(url("purchase"), same, format="json").status_code == 201


def test_received_date_rule_applies_on_update_with_the_stored_value(world: World) -> None:
    row = create("purchase", world.a, ordered_date=day(10), received_date=day(4))
    c = client(world.a)
    assert errors_of(c.patch(url("purchase", row["id"]), {"ordered_date": day(2)}, format="json"))[
        "received_date"
    ]
    assert errors_of(c.patch(url("purchase", row["id"]), {"received_date": day(11)}, format="json"))
    assert (
        c.patch(url("purchase", row["id"]), {"received_date": None}, format="json").status_code
        == 200
    )


def test_supplier_part_must_match_the_supplier_and_the_item(world: World) -> None:
    part = part_for(world.a)
    ok = good("purchase", world.a, supplier_part=part.pk)
    assert client(world.a).post(url("purchase"), ok, format="json").status_code == 201
    other_item = mk_item(world.a.tenant, "OTHER-ITEM")
    wrong_item = good("purchase", world.a, supplier_part=part.pk, item=other_item.pk)
    response = client(world.a).post(url("purchase"), wrong_item, format="json")
    assert errors_of(response)["supplier_part"][0]["code"] == "supplier_part_mismatch"
    with tenant_context(world.a.tenant):
        from catalog.models import Supplier

        other_supplier = Supplier.objects.create(name="Someone else")
    wrong_supplier = good("purchase", world.a, supplier_part=part.pk, supplier=other_supplier.pk)
    response = client(world.a).post(url("purchase"), wrong_supplier, format="json")
    assert errors_of(response)["supplier_part"][0]["code"] == "supplier_part_mismatch"


def test_changing_the_item_of_a_purchase_rechecks_its_supplier_part(world: World) -> None:
    part = part_for(world.a)
    row = create("purchase", world.a, supplier_part=part.pk)
    other_item = mk_item(world.a.tenant, "OTHER-ITEM")
    response = client(world.a).patch(
        url("purchase", row["id"]), {"item": other_item.pk}, format="json"
    )
    assert errors_of(response)["supplier_part"][0]["code"] == "supplier_part_mismatch"
    cleared = client(world.a).patch(
        url("purchase", row["id"]), {"item": other_item.pk, "supplier_part": None}, format="json"
    )
    assert cleared.status_code == 200 and body(cleared)["supplier_part"] is None


# ---- inactive items and supplier parts (owner decision 2026-12-23) ----------------------------


def _set_active(side: Side, model: Any, pk: int, active: bool) -> None:
    with tenant_context(side.tenant):
        model.objects.filter(pk=pk).update(is_active=active)


def test_a_new_purchase_on_an_inactive_item_is_refused_in_both_languages(world: World) -> None:
    assert world.a.item is not None
    _set_active(world.a, Item, world.a.item.pk, False)
    before = event_count(world.a.tenant)
    en = client(world.a).post(url("purchase"), good("purchase", world.a), format="json")
    es = client(world.a).post(url("purchase"), good("purchase", world.a), format="json", **ES)
    assert errors_of(en)["item"][0]["code"] == "item_inactive"
    assert (
        errors_of(en)["item"][0]["message"] == "This item is inactive: new purchases cannot use it."
    )
    assert "inactivo" in errors_of(es)["item"][0]["message"]
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert Purchase.objects.count() == 0


def test_a_new_purchase_on_an_inactive_supplier_part_is_refused(world: World) -> None:
    part = part_for(world.a)
    _set_active(world.a, SupplierPart, part.pk, False)
    before = event_count(world.a.tenant)
    response = client(world.a).post(
        url("purchase"), good("purchase", world.a, supplier_part=part.pk), format="json", **ES
    )
    error = errors_of(response)["supplier_part"][0]
    assert error["code"] == "supplier_part_inactive" and "inactiva" in error["message"]
    assert "item" not in errors_of(response)
    assert event_count(world.a.tenant) == before
    # without a supplier part the same purchase is fine (the item is active)
    assert (
        client(world.a).post(url("purchase"), good("purchase", world.a), format="json").status_code
        == 201
    )


def test_other_history_kinds_are_not_affected_by_an_inactive_item(world: World) -> None:
    assert world.a.item is not None
    _set_active(world.a, Item, world.a.item.pk, False)
    response = client(world.a).post(url("sale"), good("sale", world.a), format="json")
    assert response.status_code == 201  # only purchases are covered by this decision


def test_editing_a_purchase_that_keeps_its_now_inactive_references_is_allowed(
    world: World,
) -> None:
    assert world.a.item is not None
    part = part_for(world.a)
    row = create("purchase", world.a, supplier_part=part.pk)
    _set_active(world.a, Item, world.a.item.pk, False)
    _set_active(world.a, SupplierPart, part.pk, False)
    c = client(world.a)
    patched = c.patch(
        url("purchase", row["id"]), {"received_date": day(1), "quantity": 9}, format="json"
    )
    assert patched.status_code == 200 and body(patched)["quantity"] == "9.000"
    put = c.put(
        url("purchase", row["id"]),
        good("purchase", world.a, supplier_part=part.pk, quantity=4),
        format="json",
    )
    assert put.status_code == 200 and body(put)["quantity"] == "4.000"


def test_changing_a_purchase_to_an_inactive_item_or_part_is_refused(world: World) -> None:
    row = create("purchase", world.a)
    inactive = mk_item(world.a.tenant, "DEAD-ITEM")
    _set_active(world.a, Item, inactive.pk, False)
    c = client(world.a)
    before = event_count(world.a.tenant)
    moved = c.patch(url("purchase", row["id"]), {"item": inactive.pk}, format="json")
    assert errors_of(moved)["item"][0]["code"] == "item_inactive"
    # attaching an inactive supplier part (same supplier and item) is refused too
    part = part_for(world.a)
    _set_active(world.a, SupplierPart, part.pk, False)
    attached = c.patch(url("purchase", row["id"]), {"supplier_part": part.pk}, format="json")
    assert errors_of(attached)["supplier_part"][0]["code"] == "supplier_part_inactive"
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        stored = Purchase.objects.get(pk=row["id"])
        assert stored.item_id == row["item"] and stored.supplier_part_id is None


def test_reactivated_references_work_again_and_other_tenants_are_unaffected(world: World) -> None:
    assert world.a.item is not None
    _set_active(world.a, Item, world.a.item.pk, False)
    assert (
        client(world.b).post(url("purchase"), good("purchase", world.b), format="json").status_code
        == 201
    )
    assert (
        client(world.a).post(url("purchase"), good("purchase", world.a), format="json").status_code
        == 400
    )
    _set_active(world.a, Item, world.a.item.pk, True)
    assert (
        client(world.a).post(url("purchase"), good("purchase", world.a), format="json").status_code
        == 201
    )


def test_the_shared_service_refuses_inactive_references_and_needs_a_transaction(
    world: World,
) -> None:
    """The import engine (S2-05) goes through create_record: it gets the same rule."""
    from django.core.exceptions import ValidationError
    from history.services import create_record

    assert (
        world.a.item is not None and world.a.supplier is not None and world.a.location is not None
    )
    _set_active(world.a, Item, world.a.item.pk, False)
    with tenant_context(world.a.tenant):
        fields: dict[str, Any] = {
            "supplier": world.a.supplier,
            "item": world.a.item,
            "location": world.a.location,
            "ordered_date": date.today() - timedelta(days=3),
            "quantity": 2,
            "unit_cost": "1.0000",
        }
        with pytest.raises(ValidationError) as exc:
            create_record(Purchase, **fields)
        assert exc.value.error_dict["item"][0].code == "item_inactive"
        assert Purchase.objects.count() == 0


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs PostgreSQL row locks; SQLite has none"
)
def test_the_check_holds_a_row_lock_that_blocks_a_racing_deactivation(
    transactional_audit_db: None,
) -> None:
    """While a purchase transaction has checked the item, a second connection cannot lock (and so
    cannot deactivate) it: the deactivation waits for the purchase to finish, so there is no
    window between the check and the insert."""
    import threading

    from django.db import DatabaseError, transaction
    from history.services import check_purchase_references, get_default_location

    tenant = Tenant.objects.create(name="Race", slug="race")
    with tenant_context(tenant):
        item = Item.objects.create(sku="R", name="r", stock_unit="unit")
        from catalog.models import Supplier

        supplier = Supplier.objects.create(name="S")
        location = get_default_location()
    checked, release, outcome = threading.Event(), threading.Event(), []

    def purchase() -> None:
        try:
            with tenant_context(tenant), transaction.atomic():
                row = Purchase(
                    supplier=supplier,
                    item=item,
                    location=location,
                    ordered_date=date.today(),
                    quantity=1,
                    unit_cost="1",
                )
                check_purchase_references(row)
                checked.set()
                release.wait(20)
        finally:
            connection.close()

    thread = threading.Thread(target=purchase)
    thread.start()
    try:
        assert checked.wait(20)
        # a child insert (a sale of the item takes FOR KEY SHARE on it) is NOT blocked ...
        with tenant_context(tenant), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '3s'")
            Sale.objects.create(date=date.today(), item=item, location=location, quantity=1)
        # ... but a deactivation (FOR NO KEY UPDATE) still is
        with tenant_context(tenant), pytest.raises(DatabaseError), transaction.atomic():
            Item.objects.select_for_update(nowait=True, no_key=True, of=("self",)).get(pk=item.pk)
        outcome.append("blocked")
    finally:
        release.set()
        thread.join(30)
    assert outcome == ["blocked"] and not thread.is_alive()


def test_the_check_refuses_to_run_outside_a_transaction(transactional_audit_db: None) -> None:
    from history.services import check_purchase_references

    with pytest.raises(RuntimeError, match="open transaction"):
        check_purchase_references(Purchase())


def test_a_new_purchase_on_an_inactive_supplier_is_refused_even_with_an_active_part(
    world: World,
) -> None:
    from catalog.models import Supplier

    assert world.a.supplier is not None
    part = part_for(world.a)
    _set_active(world.a, Supplier, world.a.supplier.pk, False)
    before = event_count(world.a.tenant)
    response = client(world.a).post(
        url("purchase"), good("purchase", world.a, supplier_part=part.pk), format="json", **ES
    )
    error = errors_of(response)["supplier"][0]
    assert error["code"] == "supplier_inactive" and "proveedor" in error["message"]
    assert "supplier_part" not in errors_of(response)  # the part itself is active
    assert event_count(world.a.tenant) == before
    plain = client(world.a).post(url("purchase"), good("purchase", world.a), format="json")
    assert errors_of(plain)["supplier"][0]["code"] == "supplier_inactive"


def test_edits_keep_working_when_the_supplier_became_inactive_but_a_new_supplier_is_checked(
    world: World,
) -> None:
    from catalog.models import Supplier

    assert world.a.supplier is not None
    part = part_for(world.a)
    row = create("purchase", world.a, supplier_part=part.pk)
    _set_active(world.a, Supplier, world.a.supplier.pk, False)
    c = client(world.a)
    ok = c.patch(url("purchase", row["id"]), {"received_date": day(1)}, format="json")
    assert ok.status_code == 200
    with tenant_context(world.a.tenant):
        dead = Supplier.objects.create(name="Dead", is_active=False)
        item_pk = Purchase.objects.get(pk=row["id"]).item_id
    moved = c.patch(
        url("purchase", row["id"]), {"supplier": dead.pk, "supplier_part": None}, format="json"
    )
    assert errors_of(moved)["supplier"][0]["code"] == "supplier_inactive"
    assert item_pk is not None


# ---- a count flagged as a stockout ------------------------------------------------------------


def test_a_count_above_zero_cannot_be_marked_out_of_stock(world: World) -> None:
    """S2-39, on create and on a PATCH of either field alone."""

    def refused(response: Any) -> str:
        (error,) = errors_of(response)["is_stockout"]
        assert error["code"] == "stockout_with_stock"
        return str(error["message"])

    c, path = client(world.a), url("stockrecord")
    contradiction = good("stockrecord", world.a, on_hand="0.001", is_stockout=True)
    english = refused(c.post(path, contradiction, format="json"))
    assert english == "A count above 0 cannot be marked as out of stock."
    spanish = refused(c.post(path, contradiction, format="json", **ES))
    assert spanish == "Un conteo mayor que 0 no puede marcarse como sin existencias."

    empty = create("stockrecord", world.a, on_hand=0, is_stockout=True)
    refused(c.patch(url("stockrecord", empty["id"]), {"on_hand": 5}, format="json"))
    both = {"on_hand": 5, "is_stockout": False}
    assert c.patch(url("stockrecord", empty["id"]), both, format="json").status_code == 200
    refused(c.patch(url("stockrecord", empty["id"]), {"is_stockout": True}, format="json"))


def test_the_database_refuses_the_contradiction_too(world: World) -> None:
    row = create("stockrecord", world.a, on_hand=0, is_stockout=True)
    with tenant_context(world.a.tenant), pytest.raises(IntegrityError), transaction.atomic():
        StockRecord.objects.filter(pk=row["id"]).update(on_hand=5)


# ---- stockout period rules --------------------------------------------------------------------


def test_stockout_end_cannot_be_before_the_start_and_may_be_open(world: World) -> None:
    response = client(world.a).post(
        url("stockoutperiod"),
        good("stockoutperiod", world.a, start_date=day(5), end_date=day(6)),
        format="json",
    )
    assert errors_of(response)["end_date"][0]["code"] == "end_before_start"
    one_day = good("stockoutperiod", world.a, start_date=day(5), end_date=day(5))
    assert client(world.a).post(url("stockoutperiod"), one_day, format="json").status_code == 201
    row = create("stockoutperiod", world.a, start_date=day(20), end_date=None)
    assert (
        client(world.a)
        .patch(url("stockoutperiod", row["id"]), {"end_date": day(21)}, format="json")
        .status_code
        == 400
    )


# ---- uniqueness -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "other_field", "other_value"),
    [("stockrecord", "as_of_date", day(7)), ("stockoutperiod", "start_date", day(17))],
)
def test_duplicates_are_a_400_unique_never_a_500(
    world: World, kind: str, other_field: str, other_value: str
) -> None:
    first = create(kind, world.a)
    before = event_count(world.a.tenant)
    response = client(world.a).post(url(kind), good(kind, world.a), format="json")
    data = body(response)
    assert response.status_code == 400
    assert data["errors"]["non_field_errors"][0]["code"] == "unique"
    assert event_count(world.a.tenant) == before
    # Another date, another item or another location is not a duplicate.
    assert (
        client(world.a)
        .post(url(kind), good(kind, world.a, **{other_field: other_value}), format="json")
        .status_code
        == 201
    )
    new_item = mk_item(world.a.tenant, f"U-{kind}")
    assert (
        client(world.a)
        .post(url(kind), good(kind, world.a, item=new_item.pk), format="json")
        .status_code
        == 201
    )
    new_loc = mk_location(world.a.tenant, f"U-{kind}")
    assert (
        client(world.a)
        .post(url(kind), good(kind, world.a, location=new_loc.pk), format="json")
        .status_code
        == 201
    )
    # Updating a row to collide is refused; updating it to itself is fine.
    second = create(kind, world.a, **{other_field: day(60)})
    move = {other_field: first[other_field]}
    assert client(world.a).patch(url(kind, second["id"]), move, format="json").status_code == 400
    assert (
        client(world.a)
        .patch(url(kind, first["id"]), {other_field: first[other_field]}, format="json")
        .status_code
        == 200
    )


def test_another_tenant_can_hold_the_same_count(world: World) -> None:
    create("stockrecord", world.a)
    create("stockrecord", world.b)


def test_the_service_finds_a_duplicate_the_serializer_missed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model layer is the second check, and it knows the tenant (so the import gets it too)."""
    create("stockrecord", world.a)
    monkeypatch.setattr(StockRecordSerializer, "_check_unique", lambda self, attrs: None)
    before = event_count(world.a.tenant)
    response = client(world.a).post(url("stockrecord"), good("stockrecord", world.a), format="json")
    assert response.status_code == 400
    assert "unique" in json.dumps(body(response)["errors"])
    assert event_count(world.a.tenant) == before


def test_a_race_that_passes_every_validation_is_still_a_400(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both requests validate before either commits; the database constraint then refuses one."""
    import history.services as services

    create("stockrecord", world.a)
    real = StockRecordSerializer._check_unique
    calls: list[int] = []

    def blind_once(self: Any, attrs: Any) -> None:
        calls.append(1)
        if len(calls) > 1:  # the re-validation after the IntegrityError sees the duplicate
            real(self, attrs)

    monkeypatch.setattr(StockRecordSerializer, "_check_unique", blind_once)
    monkeypatch.setattr(services, "validate_record", lambda obj: None)
    before = event_count(world.a.tenant)
    response = client(world.a).post(url("stockrecord"), good("stockrecord", world.a), format="json")
    assert response.status_code == 400
    assert errors_of(response)["non_field_errors"][0]["code"] == "unique"
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert StockRecord.objects.count() == 1


# ---- update -----------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_patch_and_put_update_and_record_one_event_each(world: World, kind: str) -> None:
    row = create(kind, world.a)
    c = client(world.a)
    changes: dict[str, dict[str, Any]] = {
        "sale": {"quantity": "9.125"},
        "purchase": {"quantity": "9.125"},
        "stockrecord": {"on_hand": "0.001"},
        "stockadjustment": {"delta": "-9.125"},
        "stockoutperiod": {"end_date": None},
    }
    change = changes[kind]
    before = event_count(world.a.tenant)
    patched = c.patch(url(kind, row["id"]), change, format="json")
    assert patched.status_code == 200, body(patched)
    assert event_count(world.a.tenant) == before + 1
    event = events(world.a.tenant, f"{kind}.updated")[-1]
    (field,) = change
    assert event.payload["changes"][field]["new"] == change[field]
    assert set(event.payload["changes"]) == {field}
    # A no-op update writes nothing, so it records no event.
    c.patch(url(kind, row["id"]), change, format="json")
    assert event_count(world.a.tenant) == before + 1
    # PUT replaces the whole body.
    full = good(kind, world.a)
    put = c.put(url(kind, row["id"]), full, format="json")
    assert put.status_code == 200, body(put)
    assert event_count(world.a.tenant) == before + 2
    # Refusals record nothing.
    c.patch(url(kind, row["id"]), {"surprise": 1}, format="json")
    assert event_count(world.a.tenant) == before + 2


def test_update_by_id_is_ascii_canonical_with_a_json_404(world: World) -> None:
    row = create("sale", world.a)
    for bad in (f"+{row['id']}", f"0{row['id']}", " 1", "١"):
        response = client(world.a).get(f"{url('sale')}{bad}/")
        assert response.status_code == 404
        assert body(response)["code"] == "not_found"


# ---- list: pagination, search, ordering, filters ----------------------------------------------


def fill(kind: str, side: Side, count: int) -> list[dict[str, Any]]:
    rows = []
    for n in range(count):
        item = mk_item(side.tenant, f"F-{kind}-{n}")
        loc = side.location
        assert loc is not None
        rows.append(create(kind, side, item=item.pk, location=loc.pk))
    return rows


@pytest.mark.parametrize("kind", KINDS)
def test_pagination_default_25_max_100(world: World, kind: str) -> None:
    fill(kind, world.a, 27)
    c = client(world.a)
    first = body(c.get(url(kind)))
    assert first["count"] >= 27 and len(first["results"]) == 25 and first["next"]
    sized = body(c.get(url(kind), {"page_size": 100}))
    assert len(sized["results"]) == first["count"]
    for bad in ("0", "101", "-1", "1.5", "abc", " 5", ""):
        response = c.get(url(kind), {"page_size": bad})
        assert response.status_code == 400 and body(response)["code"] == "invalid_page_size"
    for bad in ("0", "-1", "99999", "x"):
        response = c.get(url(kind), {"page": bad})
        assert response.status_code == 400 and body(response)["code"] == "invalid_page"


@pytest.mark.parametrize("kind", KINDS)
def test_order_is_date_then_id_and_stable_across_pages(world: World, kind: str) -> None:
    field = DATE_FIELD[kind]
    for n, days_ago in enumerate((3, 9, 3, 6, 9)):
        item = mk_item(world.a.tenant, f"O-{kind}-{n}")
        extra = {field: day(days_ago), "item": item.pk}
        if kind == "stockoutperiod":
            extra["end_date"] = None
        if kind == "purchase":
            extra["received_date"] = None
        create(kind, world.a, **extra)
    c = client(world.a)
    rows = body(c.get(url(kind), {"page_size": 100}))["results"]
    keys = [(r[field], r["id"]) for r in rows]
    assert keys == sorted(keys)
    paged: list[Any] = []
    for page in (1, 2, 3):
        response = c.get(url(kind), {"page_size": 2, "page": page})
        if response.status_code == 200:
            paged += body(response)["results"]
    assert [r["id"] for r in paged] == [r["id"] for r in rows][: len(paged)]
    desc = body(c.get(url(kind), {"ordering": f"-{field}"}))["results"]
    assert [r[field] for r in desc] == sorted((r[field] for r in desc), reverse=True)


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="Reads a PostgreSQL query plan; runs in CI."
)
@pytest.mark.parametrize("sign", ["", "-"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_date_range_list_reads_its_page_from_the_date_index(
    world: World, kind: str, sign: str
) -> None:
    """S2-23. The table is tiny here, so sequential scans and sorts are priced out: the planner
    then avoids both only if an index matches the tenant filter and the (date, id) order."""
    create(kind, world.a)
    params = {"date_from": day(300), "date_to": day(1), "ordering": f"{sign}{DATE_FIELD[kind]}"}
    with CaptureQueriesContext(connection) as captured:
        response = client(world.a).get(url(kind), params)
    assert body(response)["count"] >= 1
    table = MODELS[kind]._meta.db_table
    (page_sql,) = [
        q["sql"]
        for q in captured
        if f'FROM "{table}"' in q["sql"] and "ORDER BY" in q["sql"] and "LIMIT" in q["sql"]
    ]
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_sort = off")
        cursor.execute(f"EXPLAIN {page_sql}")
        plan = "\n".join(line for (line,) in cursor.fetchall())
    assert DATE_INDEX[kind] in plan, plan
    # "Incremental Sort" (ids within one date, for a descending list) is fine; a full sort is not.
    assert not re.search(r"(?<!Incremental )Sort  \(", plan), plan


@pytest.mark.parametrize("kind", KINDS)
def test_ordering_and_unknown_parameters_are_refused_loudly(world: World, kind: str) -> None:
    c = client(world.a)
    for ordering in ("tenant", "item__tenant", "-", "a,b,c,d", "item_sku;drop", "quantity,,id"):
        response = c.get(url(kind), {"ordering": ordering})
        assert response.status_code == 400 and body(response)["code"] == "invalid_ordering"
    response = c.get(url(kind), {"nope": "1"})
    assert response.status_code == 400 and body(response)["code"] == "unknown_parameter"
    response = c.get(url(kind), {"tenant": str(world.b.tenant.pk)})
    assert response.status_code == 400
    assert c.get(url(kind), {"ordering": "item_sku,-location_code"}).status_code == 200


@pytest.mark.parametrize("kind", KINDS)
def test_search_by_item_and_location(world: World, kind: str) -> None:
    item = mk_item(world.a.tenant, "ZEBRA-9")
    create(kind, world.a, item=item.pk)
    c = client(world.a)
    found = body(c.get(url(kind), {"search": "ZEBRA"}))
    assert found["count"] == 1 and found["results"][0]["item_sku"] == "ZEBRA-9"
    assert body(c.get(url(kind), {"search": "name-ZEBRA"}))["count"] == 1
    assert body(c.get(url(kind), {"search": "no-such-thing"}))["count"] == 0
    assert body(c.get(url(kind), {"search": "MAIN"}))["count"] >= 1
    assert c.get(url(kind), {"search": "x" * 101}).status_code == 400
    assert c.get(url(kind), {"search": "a b c d e f"}).status_code == 400


@pytest.mark.parametrize("kind", KINDS)
def test_filters_by_item_location_and_dates(world: World, kind: str) -> None:
    field = DATE_FIELD[kind]
    item = mk_item(world.a.tenant, "FILT-1")
    other = mk_location(world.a.tenant, "WH-2")
    extra: dict[str, Any] = {}
    if kind == "purchase":
        extra["received_date"] = None
    if kind == "stockoutperiod":
        extra["end_date"] = None
    old_extra = {**extra, "end_date": day(39)} if kind == "stockoutperiod" else extra
    old = create(kind, world.a, item=item.pk, **{field: day(40)}, **old_extra)
    new = create(kind, world.a, item=item.pk, location=other.pk, **{field: day(2)}, **extra)
    c = client(world.a)

    def ids(**params: Any) -> list[int]:
        response = c.get(url(kind), params)
        assert response.status_code == 200, body(response)
        return [r["id"] for r in body(response)["results"]]

    assert ids(item=item.pk) == [old["id"], new["id"]]
    assert ids(item=item.pk, location=other.pk) == [new["id"]]
    assert ids(location=other.pk) == [new["id"]]
    assert ids(item=item.pk, date_from=day(10)) == [new["id"]]
    assert ids(item=item.pk, date_to=day(10)) == [old["id"]]
    assert ids(item=item.pk, date_from=day(40), date_to=day(40)) == [old["id"]]
    assert ids(item=10**9) == []
    assert ids(item=world.b.item.pk) == []  # type: ignore[union-attr]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "params",
    [
        {"item": "abc"},
        {"item": "-1"},
        {"item": "0"},
        {"item": "1.5"},
        {"item": ""},
        {"location": "x"},
        {"date_from": "2026-1-1"},
        {"date_to": "20260101"},
        {"date_from": "2026-01-01T00:00:00"},
        {"date_from": " 2026-01-01"},
        {"date_from": "2026-02-30"},
        {"date_from": ""},
        {"date_from": "2026-05-02", "date_to": "2026-05-01"},
    ],
)
def test_bad_filters_are_a_400_never_ignored(
    world: World, kind: str, params: dict[str, str]
) -> None:
    response = client(world.a).get(url(kind), params)
    assert response.status_code == 400 and body(response)["code"] == "invalid_filter"


def test_purchase_supplier_filter_and_stock_filters(world: World) -> None:
    c = client(world.a)
    create("purchase", world.a)
    assert body(c.get(url("purchase"), {"supplier": world.a.supplier.pk}))["count"] == 1  # type: ignore[union-attr]
    assert body(c.get(url("purchase"), {"supplier": world.b.supplier.pk}))["count"] == 0  # type: ignore[union-attr]
    assert c.get(url("purchase"), {"supplier": "x"}).status_code == 400
    assert c.get(url("sale"), {"supplier": "1"}).status_code == 400  # not a sale filter

    create("stockrecord", world.a, on_hand=0, is_stockout=True, source="system")
    item2 = mk_item(world.a.tenant, "SR-2")
    create("stockrecord", world.a, item=item2.pk, is_stockout=False, source="count")

    def count(**params: Any) -> int:
        response = c.get(url("stockrecord"), params)
        assert response.status_code == 200, body(response)
        return int(body(response)["count"])

    assert count(is_stockout="true") == 1 and count(is_stockout="0") == 1
    assert count(source="system") == 1 and count(source="count") == 1
    for bad in ({"is_stockout": "yes"}, {"source": "other"}, {"source": ""}, {"source": "Count"}):
        response = c.get(url("stockrecord"), bad)
        assert response.status_code == 400 and body(response)["code"] == "invalid_filter"

    create("stockadjustment", world.a, reason="loss")
    create("stockadjustment", world.a, reason="found", date=day(9))
    adj = client(world.a)
    assert body(adj.get(url("stockadjustment"), {"reason": "loss"}))["count"] == 1
    assert adj.get(url("stockadjustment"), {"reason": "theft"}).status_code == 400


def test_purchase_received_filter(world: World) -> None:
    pending = create("purchase", world.a, received_date=None)
    received = create("purchase", world.a, ordered_date=day(9), received_date=day(4))
    c = client(world.a)

    def ids(value: str) -> list[int]:
        return [r["id"] for r in body(c.get(url("purchase"), {"received": value}))["results"]]

    assert ids("false") == [pending["id"]]
    assert ids("true") == [received["id"]]
    response = c.get(url("purchase"), {"received": "pending"})
    assert response.status_code == 400 and body(response)["code"] == "invalid_filter"
    assert c.get(url("sale"), {"received": "true"}).status_code == 400  # not a sale filter


@pytest.mark.parametrize("kind", KINDS)
def test_rows_carry_the_stock_unit_of_their_item(world: World, kind: str) -> None:
    with tenant_context(world.a.tenant):
        item = Item.objects.create(sku="KG-1", name="cheese", stock_unit="kg")
    row = create(kind, world.a, item=item.pk)
    assert row["item_stock_unit"] == "kg"
    c = client(world.a)
    assert body(c.get(url(kind, row["id"])))["item_stock_unit"] == "kg"
    sent = c.patch(url(kind, row["id"]), {"item_stock_unit": "lb"}, format="json")
    assert sent.status_code == 200 and body(sent)["item_stock_unit"] == "kg"  # read only
    with tenant_context(world.a.tenant):
        assert Item.objects.get(pk=item.pk).stock_unit == "kg"


# ---- stock overview ---------------------------------------------------------------------------

OVERVIEW = "/api/stock-overview/"


def test_overview_shows_the_latest_count_of_active_items_and_says_when_there_is_none(
    world: World,
) -> None:
    counted, never = mk_item(world.a.tenant, "OV-1"), mk_item(world.a.tenant, "OV-2")
    inactive = mk_item(world.a.tenant, "OV-3")
    create("stockrecord", world.a, item=counted.pk, as_of_date=day(3), on_hand="7.250")
    create("stockrecord", world.a, item=counted.pk, as_of_date=day(30), on_hand="99")
    with tenant_context(world.a.tenant):
        Item.objects.filter(pk=inactive.pk).update(is_active=False)
    data = body(client(world.a, "viewer").get(OVERVIEW, {"search": "OV-"}))
    assert data["results"] == [
        {
            "id": counted.pk,
            "sku": "OV-1",
            "name": "name-OV-1",
            "stock_unit": "unit",
            "latest_on_hand": "7.250",
            "latest_count_date": day(3),
            "forecast": None,
        },
        {
            "id": never.pk,
            "sku": "OV-2",
            "name": "name-OV-2",
            "stock_unit": "unit",
            "latest_on_hand": None,
            "latest_count_date": None,
            "forecast": None,
        },
    ]


def test_overview_never_shows_another_tenants_count(world: World) -> None:
    mine = mk_item(world.a.tenant, "SAME-1")
    theirs = mk_item(world.b.tenant, "SAME-1")
    create("stockrecord", world.b, item=theirs.pk, on_hand="55")
    rows = body(client(world.a).get(OVERVIEW, {"search": "SAME-1"}))["results"]
    assert [(r["id"], r["latest_on_hand"]) for r in rows] == [(mine.pk, None)]


def test_overview_is_read_only_ordered_and_strict(world: World) -> None:
    for sku in ("ORD-2", "ORD-1"):
        mk_item(world.a.tenant, sku)
    c = client(world.a)
    skus = [r["sku"] for r in body(c.get(OVERVIEW, {"search": "ORD-"}))["results"]]
    assert skus == ["ORD-1", "ORD-2"]
    down = body(c.get(OVERVIEW, {"search": "ORD-", "ordering": "-sku"}))["results"]
    assert [r["sku"] for r in down] == ["ORD-2", "ORD-1"]
    assert c.get(OVERVIEW, {"is_active": "false"}).status_code == 400
    for method in ("post", "put", "patch", "delete"):
        assert getattr(c, method)(OVERVIEW, {}, format="json").status_code == 405


def test_overview_makes_a_fixed_number_of_queries(
    world: World, django_assert_max_num_queries: Any
) -> None:
    c = client(world.a)
    for n in range(12):
        item = mk_item(world.a.tenant, f"Q-{n}")
        create("stockrecord", world.a, item=item.pk)
    with django_assert_max_num_queries(12):
        assert len(body(c.get(OVERVIEW, {"search": "Q-"}))["results"]) == 12


def test_filter_params_of_other_resources_are_unknown(world: World) -> None:
    c = client(world.a)
    assert c.get(url("sale"), {"is_stockout": "true"}).status_code == 400
    assert c.get(url("stockoutperiod"), {"reason": "loss"}).status_code == 400


# ---- audit ------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_refusals_record_no_audit_event_and_write_no_row(world: World, kind: str) -> None:
    before_events = event_count(world.a.tenant)
    with tenant_context(world.a.tenant):
        before_rows = MODELS[kind].objects.count()
    c = client(world.a)
    attempts: list[dict[str, Any]] = [
        {"surprise": 1},
        {"item": 10**9},
        {"location": None},
        {DATE_FIELD[kind]: "bad"},
    ]
    for override in attempts:
        assert c.post(url(kind), good(kind, world.a, **override), format="json").status_code == 400
    assert (
        client(world.a, "viewer").post(url(kind), good(kind, world.a), format="json").status_code
        == 403
    )
    assert event_count(world.a.tenant) == before_events
    with tenant_context(world.a.tenant):
        assert MODELS[kind].objects.count() == before_rows


def test_a_failing_audit_write_rolls_the_row_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import history.views  # noqa: F401
    from catalog import views as catalog_views

    def boom(**_: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(catalog_views, "record_created", boom)
    c = client(world.a)
    c.raise_request_exception = False
    response = c.post(url("sale"), good("sale", world.a), format="json")
    assert response.status_code == 500
    with tenant_context(world.a.tenant):
        assert Sale.objects.count() == 1  # only the world's own sale


# ---- i18n -------------------------------------------------------------------------------------


def test_messages_are_in_the_callers_language(world: World) -> None:
    sent = good("sale", world.a)
    del sent["location"]
    response = client(world.a).post(url("sale"), sent, format="json", **ES)
    message = errors_of(response)["location"][0]["message"]
    assert "ubicación" in message
    english = client(world.a).post(url("sale"), sent, format="json")
    assert "location" in errors_of(english)["location"][0]["message"]
    bad_date = client(world.a).post(
        url("sale"), good("sale", world.a, date="2026-1-1"), format="json", **ES
    )
    assert "AAAA-MM-DD" in errors_of(bad_date)["date"][0]["message"]
    out_of_range = client(world.a).post(
        url("sale"), good("sale", world.a, date="1800-01-01"), format="json", **ES
    )
    assert "1900-01-01" in errors_of(out_of_range)["date"][0]["message"]
    purchase = client(world.a).post(
        url("purchase"),
        good("purchase", world.a, ordered_date=day(5), received_date=day(6)),
        format="json",
        **ES,
    )
    assert "recepción" in errors_of(purchase)["received_date"][0]["message"]
    flt = client(world.a).get(url("sale"), {"date_from": "x"}, **ES)
    assert "AAAA-MM-DD" in body(flt)["detail"]
    dup_row = create("stockrecord", world.a)
    assert dup_row
    dup = client(world.a).post(
        url("stockrecord"), good("stockrecord", world.a), format="json", **ES
    )
    assert "Ya existe" in body(dup)["errors"]["non_field_errors"][0]["message"]


# ---- harness coverage -------------------------------------------------------------------------


def test_every_history_route_is_in_the_cross_tenant_registry_with_all_declarations() -> None:
    expected = {f"history:{kind}-{suffix}" for kind in KINDS for suffix in ("list", "detail")}
    expected.add("history:stockoverview-list")
    assert expected <= REGISTRY.names
    for endpoint in REGISTRY.endpoints:
        if not endpoint.url_name.startswith("history:"):
            continue
        if endpoint.url_name == "history:stockoverview-list":
            assert not endpoint.writable and endpoint.read_only_reason
            assert (endpoint.page_size_param, endpoint.max_page_size) == ("page_size", 100)
            continue
        assert endpoint.foreign_fk_payload is not None and endpoint.missing_fk_payload is not None
        assert endpoint.own_payload is not None
        if endpoint.kind == "list":
            assert (endpoint.page_size_param, endpoint.max_page_size) == ("page_size", 100)
        else:
            assert not endpoint.deletable and endpoint.not_deletable_reason


# ---- services (shared with the import) --------------------------------------------------------


def test_the_service_applies_the_default_only_when_asked(world: World) -> None:
    from history.services import LocationRuleError, create_record

    assert world.a.item is not None
    with tenant_context(world.a.tenant):
        with pytest.raises(LocationRuleError) as raised:
            create_record(Sale, date=date.today(), item=world.a.item, quantity=1)
        assert raised.value.code == "location_required"
        sale = create_record(
            Sale, use_default_location=True, date=date.today(), item=world.a.item, quantity=1
        )
        assert sale.location.is_default


# ---- stockout periods: date_from/date_to select OVERLAPPING periods ---------------------------


def test_stockout_date_filters_use_overlap_semantics(world: World) -> None:
    def mk(n: int, start: int, end: int | None) -> int:
        item = mk_item(world.a.tenant, f"OV-{n}")
        row = create(
            "stockoutperiod",
            world.a,
            item=item.pk,
            start_date=day(start),
            end_date=None if end is None else day(end),
        )
        return int(row["id"])

    open_old = mk(1, 100, None)  # began long ago and still runs
    before_from = mk(2, 50, 20)  # starts before date_from, ends inside the range
    after_to = mk(3, 14, 3)  # starts inside the range, ends after date_to
    outside_old = mk(4, 90, 80)  # entirely before the range
    outside_new = mk(5, 4, 2)  # entirely after the range
    ends_on_from = mk(6, 60, 30)  # ends exactly on date_from (inclusive)
    starts_on_to = mk(7, 10, 8)  # starts exactly on date_to (inclusive)
    c = client(world.a)

    def ids(**params: str) -> set[int]:
        response = c.get(url("stockoutperiod"), {"page_size": "100", **params})
        assert response.status_code == 200, body(response)
        return {r["id"] for r in body(response)["results"]}

    got = ids(date_from=day(30), date_to=day(10))
    assert got == {open_old, before_from, after_to, ends_on_from, starts_on_to}
    assert outside_old not in got and outside_new not in got
    assert ids(date_from=day(30)) >= {open_old, before_from, ends_on_from, after_to, outside_new}
    assert outside_old not in ids(date_from=day(30))
    only_to = ids(date_to=day(60))
    assert open_old in only_to and outside_old in only_to and outside_new not in only_to
    assert ids(date_from=day(29), date_to=day(29)) == {open_old, before_from}
    assert ends_on_from not in ids(date_from=day(29))
    assert c.get(url("stockoutperiod"), {"date_from": day(1), "date_to": day(5)}).status_code == 400
