"""S2-03: items, suppliers, supplier parts and locations (FR-B1, FR-B5, FR-G1).

The cross-tenant scenarios for every route live in tests/test_cross_tenant_endpoints.py (the
production registry). This file tests behaviour: roles, validation, pagination, search, ordering,
filters, deactivation, the in-use refusal, audit events and both languages.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from accounts.roles import Role
from audit.models import AuditEvent
from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.views import CatalogViewSet
from django.urls import reverse
from history.models import Purchase
from rest_framework.response import Response
from rest_framework.test import APIClient
from rest_framework.views import APIView
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.routes import enumerate_routes
from tests.harness.world import Side, World

ES: Any = {"HTTP_ACCEPT_LANGUAGE": "es"}
EN: Any = {"HTTP_ACCEPT_LANGUAGE": "en"}


def url(name: str, **kwargs: Any) -> str:
    return reverse(f"catalog:{name}", kwargs=kwargs or None)


def client(side: Side, role: str = "admin") -> APIClient:
    return World.client_for(side.users[role])


def body(response: Any) -> Any:
    assert isinstance(response, Response)
    data: Any = json.loads(response.content)
    return data


def mk_item(tenant: Tenant, sku: str = "SKU-1", **kwargs: Any) -> Item:
    with tenant_context(tenant):
        values: dict[str, Any] = {"name": f"name-{sku}", "stock_unit": "unit", **kwargs}
        item: Item = Item.objects.create(sku=sku, **values)
        return item


def mk_supplier(tenant: Tenant, name: str = "Acme", **kwargs: Any) -> Supplier:
    with tenant_context(tenant):
        supplier: Supplier = Supplier.objects.create(name=name, **kwargs)
        return supplier


def mk_part(tenant: Tenant, supplier: Supplier, item: Item, **kwargs: Any) -> SupplierPart:
    values: dict[str, Any] = {
        "pack_unit": "box",
        "lead_time_days": 7,
        "unit_cost": "1.5000",
        **kwargs,
    }
    with tenant_context(tenant):
        part: SupplierPart = SupplierPart.objects.create(supplier=supplier, item=item, **values)
        return part


def events(tenant: Tenant, event_type: str | None = None) -> list[AuditEvent]:
    with tenant_context(tenant):
        rows = AuditEvent.objects.all()
        if event_type is not None:
            rows = rows.filter(event_type=event_type)
        return list(rows.order_by("id"))


def event_count(tenant: Tenant) -> int:
    return len(events(tenant))


ITEM = {"sku": "A-1", "name": "Widget", "stock_unit": "unit"}


def part_body(sup: Supplier, it: Item, **overrides: Any) -> dict[str, Any]:
    return {
        "supplier": sup.pk,
        "item": it.pk,
        "moq": 10,
        "pack_size": 5,
        "pack_unit": "box",
        "lead_time_days": 14,
        "unit_cost": "3.2500",
        **overrides,
    }


def a_pair(world: World) -> tuple[Supplier, Item]:
    assert world.a.supplier is not None and world.a.item is not None
    return world.a.supplier, world.a.item


def b_pair(world: World) -> tuple[Supplier, Item]:
    assert world.b.supplier is not None and world.b.item is not None
    return world.b.supplier, world.b.item


# ---- permissions ------------------------------------------------------------------------------


def test_every_catalog_route_needs_a_role_permission_and_the_tenant_mixin() -> None:
    """No catalog view relies on the default or opts out: reads need VIEW, writes EDIT_DATA."""
    from django.test import RequestFactory
    from rest_framework.request import Request
    from tenants.api import TenantContextMixin

    seen = 0
    for route in enumerate_routes("config.urls"):
        view_class: Any = getattr(route.callback, "cls", None)
        if route.name is None or not route.name.startswith("catalog:"):
            continue
        seen += 1
        if route.name == "catalog:unit-list":
            # reference data: a plain view, VIEW for GET, and no other method is routed
            assert issubclass(view_class, TenantContextMixin)
            assert [p.__name__ for p in view_class.permission_classes] == ["Can_view"]
            assert view_class.http_method_names == APIView.http_method_names
            assert {m for m in view_class.http_method_names if hasattr(view_class, m)} - {
                "options"
            } == {"get"}
            continue
        assert issubclass(view_class, TenantContextMixin), route.name
        assert issubclass(view_class, CatalogViewSet), route.name
        assert [p.__name__ for p in view_class.permission_classes] == ["Can_view"], route.name
        for method, expected in (
            ("GET", "Can_view"),
            ("HEAD", "Can_view"),
            ("OPTIONS", "Can_view"),
            ("POST", "Can_edit_data"),
            ("PUT", "Can_edit_data"),
            ("PATCH", "Can_edit_data"),
            ("DELETE", "Can_edit_data"),  # permission first; the route itself answers 405
        ):
            view = view_class()
            view.request = Request(RequestFactory().generic(method, "/"))
            assert [type(p).__name__ for p in view.get_permissions()] == [expected], (
                route.name,
                method,
            )
    # category, item, supplier, supplier part: list + detail each, location list, units
    assert seen == 10


@pytest.mark.parametrize("role", [r.value for r in Role])
def test_roles_for_items(world: World, role: str) -> None:
    can_write = role in ("admin", "buyer")
    c = client(world.a, role)
    item = world.a.item
    assert item is not None
    assert c.get(url("item-list")).status_code == 200
    assert c.get(url("item-detail", pk=item.pk)).status_code == 200
    created = c.post(url("item-list"), ITEM, format="json")
    patched = c.patch(url("item-detail", pk=item.pk), {"name": "New"}, format="json")
    put = c.put(url("item-detail", pk=item.pk), {**ITEM, "sku": "P-1"}, format="json")
    got = (created.status_code, patched.status_code, put.status_code)
    assert got == ((201, 200, 200) if can_write else (403, 403, 403))


@pytest.mark.parametrize("role", [r.value for r in Role])
def test_roles_for_suppliers_parts_and_locations(world: World, role: str) -> None:
    can_write = role in ("admin", "buyer")
    c = client(world.a, role)
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item)
    assert c.get(url("supplier-list")).status_code == 200
    assert c.get(url("supplierpart-list")).status_code == 200
    assert c.get(url("supplierpart-detail", pk=part.pk)).status_code == 200
    assert c.get(url("location-list")).status_code == 200
    created = c.post(url("supplier-list"), {"name": "New"}, format="json")
    deleted = c.delete(url("supplierpart-detail", pk=part.pk))
    # nobody deletes a supplier part: viewers are refused first, writers get 405
    assert (created.status_code, deleted.status_code) == ((201, 405) if can_write else (403, 403))


def test_anonymous_and_outsiders_are_refused_on_every_method(world: World) -> None:
    for caller in (APIClient(), World.client_for(world.no_membership)):
        for name in ("item-list", "supplier-list", "supplierpart-list", "location-list"):
            for method in ("get", "post", "put", "patch", "delete"):
                response = getattr(caller, method)(url(name), {}, format="json")
                assert response.status_code in (401, 403), (name, method)


def test_a_viewer_cannot_use_any_write_even_with_a_bad_body(world: World) -> None:
    """The permission is checked before the body: a refusal never leaks a validation detail."""
    before = event_count(world.a.tenant)
    response = client(world.a, "viewer").post(url("item-list"), {"sku": ""}, format="json")
    assert response.status_code == 403 and set(body(response)) == {"code", "detail"}
    assert event_count(world.a.tenant) == before


# ---- create and validation --------------------------------------------------------------------


def test_create_item_returns_201_and_records_one_audit_event(world: World) -> None:
    c = client(world.a)
    before = event_count(world.a.tenant)
    response = c.post(url("item-list"), ITEM, format="json")
    assert response.status_code == 201
    data = body(response)
    assert data == {
        "id": data["id"],
        "net_content_quantity": None,
        "net_content_unit": None,
        "category": None,
        "category_name": None,
        "net_content_label": None,
        "min_stock": None,
        "max_stock": None,
        "is_active": True,
        **ITEM,
    }
    created = events(world.a.tenant, "item.created")
    assert event_count(world.a.tenant) == before + 1 and len(created) == 1
    event = created[0]
    assert event.actor_id == world.a.users["admin"].pk
    assert (event.target_model, event.target_id) == ("catalog.Item", str(data["id"]))
    after = event.payload["after"]
    assert after["sku"] == "A-1" and after["id"] == data["id"] and "tenant_id" not in after
    assert events(world.b.tenant, "item.created") == []


def test_the_tenant_comes_from_the_caller_never_from_the_body(world: World) -> None:
    response = client(world.a).post(
        url("item-list"), {**ITEM, "tenant": world.b.tenant.pk}, format="json"
    )
    assert response.status_code == 400
    assert body(response)["errors"]["tenant"][0]["code"] == "unknown_field"
    with tenant_context(world.b.tenant):
        assert not Item.objects.filter(sku="A-1").exists()


@pytest.mark.parametrize(
    ("overrides", "field", "code"),
    [
        ({"sku": ""}, "sku", "blank"),
        ({"sku": " A-1"}, "sku", "whitespace"),
        ({"name": "x "}, "name", "whitespace"),
        ({"name": "   "}, "name", "whitespace"),
        ({"sku": "x" * 101}, "sku", "max_length"),
        ({"name": "x" * 201}, "name", "max_length"),
        ({"stock_unit": "kilo"}, "stock_unit", "invalid_choice"),
        ({"stock_unit": "KG"}, "stock_unit", "invalid_choice"),
        ({"stock_unit": "Kg"}, "stock_unit", "invalid_choice"),
        ({"stock_unit": " kg"}, "stock_unit", "invalid_choice"),
        ({"stock_unit": ""}, "stock_unit", "invalid_choice"),
        ({"stock_unit": "x" * 21}, "stock_unit", "invalid_choice"),
        ({"stock_unit": 1}, "stock_unit", "invalid_type"),
        ({"stock_unit": True}, "stock_unit", "invalid_type"),
        ({"stock_unit": None}, "stock_unit", "null"),
        ({"unit_of_measure": "ea"}, "unit_of_measure", "unknown_field"),
        ({"pack_size": 3}, "pack_size", "unknown_field"),
        ({"net_content_quantity": "5"}, "net_content_unit", "net_content_incomplete"),
        ({"net_content_unit": "lb"}, "net_content_quantity", "net_content_incomplete"),
        (
            {"net_content_quantity": None, "net_content_unit": "lb"},
            "net_content_quantity",
            "net_content_incomplete",
        ),
        (
            {"net_content_quantity": "5", "net_content_unit": "box"},
            "net_content_unit",
            "invalid_choice",
        ),
        (
            {"net_content_quantity": "5", "net_content_unit": "unit"},
            "net_content_unit",
            "invalid_choice",
        ),
        (
            {"net_content_quantity": "5", "net_content_unit": "LB"},
            "net_content_unit",
            "invalid_choice",
        ),
        ({"net_content_quantity": "5", "net_content_unit": 5}, "net_content_unit", "invalid_type"),
        (
            {"net_content_quantity": "0", "net_content_unit": "lb"},
            "net_content_quantity",
            "min_value",
        ),
        (
            {"net_content_quantity": "-1", "net_content_unit": "lb"},
            "net_content_quantity",
            "min_value",
        ),
        (
            {"net_content_quantity": "-0", "net_content_unit": "lb"},
            "net_content_quantity",
            "negative_zero",
        ),
        (
            {"net_content_quantity": 5.5, "net_content_unit": "lb"},
            "net_content_quantity",
            "float_not_allowed",
        ),
        (
            {"net_content_quantity": True, "net_content_unit": "lb"},
            "net_content_quantity",
            "float_not_allowed",
        ),
        (
            {"net_content_quantity": "1.2345", "net_content_unit": "lb"},
            "net_content_quantity",
            "max_decimal_places",
        ),
        (
            {"net_content_quantity": "1" * 10, "net_content_unit": "lb"},
            "net_content_quantity",
            "max_whole_digits",
        ),
        (
            {"net_content_quantity": "1e2", "net_content_unit": "lb"},
            "net_content_quantity",
            "invalid",
        ),
        (
            {"net_content_quantity": "NaN", "net_content_unit": "lb"},
            "net_content_quantity",
            "invalid",
        ),
        (
            {"net_content_quantity": " 5", "net_content_unit": "lb"},
            "net_content_quantity",
            "invalid",
        ),
        (
            {"net_content_quantity": "+5", "net_content_unit": "lb"},
            "net_content_quantity",
            "invalid",
        ),
        (
            {"net_content_quantity": "\u0665", "net_content_unit": "lb"},
            "net_content_quantity",
            "invalid",
        ),
        ({"sku": None}, "sku", "null"),
        ({"is_active": "yes"}, "is_active", "invalid"),
        ({"is_active": 1}, "is_active", "invalid"),
        ({"surprise": 1}, "surprise", "unknown_field"),
        ({"sku": "a\x00b"}, "sku", "null_characters_not_allowed"),
        ({"sku": 123}, "sku", "invalid_type"),
        ({"sku": 1.50}, "sku", "invalid_type"),
        ({"name": True}, "name", "invalid_type"),
        ({"name": ["x"]}, "name", "invalid_type"),
        ({"sku": "a\nb"}, "sku", "control_characters"),
        ({"sku": "a\x85b"}, "sku", "control_characters"),
        ({"name": "evil\u202egnp"}, "name", "control_characters"),
        ({"name": "x\u2067y"}, "name", "control_characters"),
    ],
)
def test_item_validation_errors_are_400_with_field_codes(
    world: World, overrides: dict[str, Any], field: str, code: str
) -> None:
    before = event_count(world.a.tenant)
    response = client(world.a).post(url("item-list"), {**ITEM, **overrides}, format="json")
    assert response.status_code == 400
    data = body(response)
    assert data["code"] == "invalid_request" and data["detail"]
    assert data["errors"][field][0]["code"] == code
    assert event_count(world.a.tenant) == before  # a refusal records nothing
    with tenant_context(world.a.tenant):
        assert Item.objects.filter(sku__in=["A-1", " A-1"]).count() == 0


def test_item_required_fields_and_net_content_is_optional(world: World) -> None:
    response = client(world.a).post(url("item-list"), {}, format="json")
    errors = body(response)["errors"]
    assert {k: v[0]["code"] for k, v in errors.items()} == {
        "sku": "required",
        "name": "required",
        "stock_unit": "required",
    }
    ok = client(world.a).post(url("item-list"), ITEM, format="json")
    assert body(ok)["net_content_quantity"] is None and body(ok)["net_content_unit"] is None


def test_body_must_be_a_json_object(world: World) -> None:
    c = client(world.a)
    payloads: list[Any] = [[], "x", 3, None]
    for payload in payloads:
        response = c.post(url("item-list"), payload, format="json")
        assert response.status_code == 400, payload
    form = c.post(url("item-list"), ITEM)  # multipart is not accepted: JSON only
    assert form.status_code == 415


@pytest.mark.parametrize(
    ("overrides", "field", "code"),
    [
        ({"moq": 0}, "moq", "min_value"),
        ({"pack_size": 0}, "pack_size", "min_value"),
        ({"pack_unit": "kg"}, "pack_unit", "invalid_choice"),  # weight is not a packaging unit
        ({"pack_unit": "unit"}, "pack_unit", "invalid_choice"),
        ({"pack_unit": "dozen"}, "pack_unit", "invalid_choice"),
        ({"pack_unit": "BOX"}, "pack_unit", "invalid_choice"),
        ({"pack_unit": ""}, "pack_unit", "invalid_choice"),
        ({"pack_unit": 3}, "pack_unit", "invalid_type"),
        ({"pack_unit": None}, "pack_unit", "null"),
        ({"is_active": "yes"}, "is_active", "invalid"),
        ({"lead_time_days": -1}, "lead_time_days", "min_value"),
        ({"unit_cost": "-0.01"}, "unit_cost", "min_value"),
        ({"unit_cost": -1}, "unit_cost", "min_value"),
        ({"unit_cost": 1.5}, "unit_cost", "float_not_allowed"),
        ({"unit_cost": 0.0}, "unit_cost", "float_not_allowed"),
        ({"unit_cost": True}, "unit_cost", "float_not_allowed"),
        ({"unit_cost": "abc"}, "unit_cost", "invalid"),
        ({"unit_cost": "NaN"}, "unit_cost", "invalid"),
        ({"unit_cost": "Infinity"}, "unit_cost", "invalid"),
        ({"unit_cost": "1.23456"}, "unit_cost", "max_decimal_places"),
        ({"unit_cost": "1" * 11}, "unit_cost", "max_whole_digits"),
        ({"unit_cost": None}, "unit_cost", "null"),
        ({"lead_time_days": 1.5}, "lead_time_days", "invalid"),
        ({"supplier": None}, "supplier", "null"),
        ({"item": "abc"}, "item", "does_not_exist"),
        ({"item": True}, "item", "does_not_exist"),
        ({"item": 1.5}, "item", "does_not_exist"),
        ({"supplier": "1"}, "supplier", "does_not_exist"),
        ({"supplier": 1.0}, "supplier", "does_not_exist"),
        ({"unit_cost": " 1"}, "unit_cost", "invalid"),
        ({"unit_cost": "1 "}, "unit_cost", "invalid"),
        ({"unit_cost": "+1"}, "unit_cost", "invalid"),
        ({"unit_cost": "1e2"}, "unit_cost", "invalid"),
        ({"unit_cost": "-0"}, "unit_cost", "negative_zero"),
        ({"unit_cost": "-0.0000"}, "unit_cost", "negative_zero"),
        ({"unit_cost": "1" * 41}, "unit_cost", "invalid"),
    ],
)
def test_supplier_part_validation_errors(
    world: World, overrides: dict[str, Any], field: str, code: str
) -> None:
    supplier, item = a_pair(world)
    before = event_count(world.a.tenant)
    response = client(world.a).post(
        url("supplierpart-list"), part_body(supplier, item, **overrides), format="json"
    )
    assert response.status_code == 400
    assert body(response)["errors"][field][0]["code"] == code
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert SupplierPart.objects.count() == 0


def test_supplier_part_boundary_values_are_accepted(world: World) -> None:
    supplier, item = a_pair(world)
    c = client(world.a)
    response = c.post(
        url("supplierpart-list"),
        part_body(supplier, item, moq=1, pack_size=1, lead_time_days=0, unit_cost="0"),
        format="json",
    )
    assert response.status_code == 201
    data = body(response)
    assert (data["moq"], data["pack_size"], data["lead_time_days"]) == ("1.000", "1.000", 0)
    assert data["unit_cost"] == "0.0000"  # money is a string: never a float
    assert data["supplier_name"] == supplier.name and data["item_sku"] == item.sku
    other = mk_item(world.a.tenant, "SKU-INT")
    by_int = c.post(
        url("supplierpart-list"),
        part_body(supplier, other, unit_cost=5, lead_time_days=2_147_483_647),
        format="json",
    )
    assert by_int.status_code == 201 and body(by_int)["unit_cost"] == "5.0000"


def test_supplier_part_money_is_exact_decimal(world: World) -> None:
    supplier, item = a_pair(world)
    response = client(world.a).post(
        url("supplierpart-list"), part_body(supplier, item, unit_cost="0.1000"), format="json"
    )
    assert body(response)["unit_cost"] == "0.1000"
    with tenant_context(world.a.tenant):
        assert SupplierPart.objects.get().unit_cost == Decimal("0.1000")


# ---- related rows of another tenant -----------------------------------------------------------


def test_another_tenants_supplier_or_item_is_refused_like_a_missing_one(world: World) -> None:
    supplier, item = a_pair(world)
    foreign_supplier, foreign_item = b_pair(world)
    c = client(world.a)
    before = event_count(world.a.tenant)
    foreign = c.post(url("supplierpart-list"), part_body(foreign_supplier, item), format="json")
    missing = c.post(
        url("supplierpart-list"), {**part_body(supplier, item), "supplier": 10**9}, format="json"
    )
    assert foreign.status_code == missing.status_code == 400
    assert body(foreign)["errors"]["supplier"][0]["code"] == "does_not_exist"
    assert body(foreign) == body(missing)  # identical bodies: nothing reveals that the id exists
    foreign_item_response = c.post(
        url("supplierpart-list"), part_body(supplier, foreign_item), format="json"
    )
    assert foreign_item_response.status_code == 400
    assert body(foreign_item_response)["errors"]["item"][0]["code"] == "does_not_exist"
    assert event_count(world.a.tenant) == before
    with tenant_context(world.b.tenant):
        assert SupplierPart.objects.count() == 0


def test_the_error_message_does_not_echo_the_id(world: World) -> None:
    supplier, item = a_pair(world)
    marker = 987654321
    response = client(world.a).post(
        url("supplierpart-list"), {**part_body(supplier, item), "supplier": marker}, format="json"
    )
    assert response.status_code == 400 and str(marker) not in response.content.decode()


# ---- uniqueness -------------------------------------------------------------------------------


def test_duplicate_sku_is_a_400_in_the_same_tenant_but_fine_in_another(world: World) -> None:
    c = client(world.a)
    assert c.post(url("item-list"), ITEM, format="json").status_code == 201
    before = event_count(world.a.tenant)
    dup = c.post(url("item-list"), ITEM, format="json")
    assert dup.status_code == 400
    assert body(dup)["errors"]["sku"][0]["code"] == "unique"
    assert event_count(world.a.tenant) == before
    assert client(world.b).post(url("item-list"), ITEM, format="json").status_code == 201


def test_duplicate_supplier_name_and_supplier_part_pair(world: World) -> None:
    c = client(world.a)
    assert c.post(url("supplier-list"), {"name": "S"}, format="json").status_code == 201
    dup = c.post(url("supplier-list"), {"name": "S"}, format="json")
    assert dup.status_code == 400 and body(dup)["errors"]["name"][0]["code"] == "unique"
    supplier, item = a_pair(world)
    payload = part_body(supplier, item)
    assert c.post(url("supplierpart-list"), payload, format="json").status_code == 201
    again = c.post(url("supplierpart-list"), payload, format="json")
    assert again.status_code == 400
    assert body(again)["errors"]["non_field_errors"][0]["code"] == "unique"


def test_update_to_a_taken_sku_is_a_400_but_keeping_your_own_is_fine(world: World) -> None:
    c = client(world.a)
    first, second = mk_item(world.a.tenant, "ONE"), mk_item(world.a.tenant, "TWO")
    clash = c.patch(url("item-detail", pk=second.pk), {"sku": "ONE"}, format="json")
    assert clash.status_code == 400 and body(clash)["errors"]["sku"][0]["code"] == "unique"
    keep = {"sku": "ONE", "name": "renamed"}
    assert c.patch(url("item-detail", pk=first.pk), keep, format="json").status_code == 200


def test_a_unique_constraint_race_is_a_400_not_a_500(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both requests pass validation; the database constraint refuses the second insert."""
    from catalog.serializers import ItemSerializer

    mk_item(world.a.tenant, "A-1")
    real = ItemSerializer.validate_sku
    calls = {"n": 0}

    def blind_the_first_time(self: Any, value: str) -> str:
        calls["n"] += 1
        return value if calls["n"] == 1 else str(real(self, value))

    monkeypatch.setattr(ItemSerializer, "validate_sku", blind_the_first_time)
    before = event_count(world.a.tenant)
    response = client(world.a).post(url("item-list"), ITEM, format="json")
    assert response.status_code == 400
    assert body(response)["errors"]["sku"][0]["code"] == "unique" and calls["n"] == 2
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert Item.objects.filter(sku="A-1").count() == 1


def test_an_integrity_error_that_is_not_a_duplicate_is_not_hidden(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from catalog.serializers import ItemSerializer
    from django.db import IntegrityError

    def boom(self: Any, validated_data: Any) -> Any:
        raise IntegrityError("something else")

    monkeypatch.setattr(ItemSerializer, "create", boom)
    with pytest.raises(IntegrityError):
        client(world.a).post(url("item-list"), ITEM, format="json")


# ---- retrieve ---------------------------------------------------------------------------------


def test_retrieve_and_not_found(world: World) -> None:
    assert world.a.item is not None and world.b.item is not None
    c = client(world.a)
    ok = c.get(url("item-detail", pk=world.a.item.pk))
    assert ok.status_code == 200 and body(ok)["sku"] == world.a.item.sku
    canonical = world.a.item.pk
    for pk in (
        world.b.item.pk,
        10**9,
        10**30,
        "abc",
        f"+{canonical}",
        f"0{canonical}",
        f" {canonical}",
        "\u0661",
        f"{canonical}\u0660",
    ):
        response = c.get(f"/api/items/{pk}/")
        assert response.status_code == 404, pk
        assert body(response)["code"] == "not_found"


def test_detail_ignores_list_parameters(world: World) -> None:
    assert world.a.item is not None
    response = client(world.a).get(url("item-detail", pk=world.a.item.pk) + "?search=nomatch")
    assert response.status_code == 200


# ---- update and deactivation ------------------------------------------------------------------


def test_deactivate_and_reactivate_an_item_through_update(world: World) -> None:
    assert world.a.item is not None
    c = client(world.a)
    detail = url("item-detail", pk=world.a.item.pk)
    off = c.patch(detail, {"is_active": False}, format="json")
    assert off.status_code == 200 and body(off)["is_active"] is False
    updated = events(world.a.tenant, "item.updated")
    assert len(updated) == 1
    assert updated[0].payload == {"changes": {"is_active": {"old": True, "new": False}}}
    assert c.get(url("item-list") + "?is_active=false").json()["count"] == 1
    assert c.get(url("item-list") + "?is_active=true").json()["count"] == 0
    on = c.put(detail, {**ITEM, "is_active": True}, format="json")
    assert on.status_code == 200 and body(on)["is_active"] is True
    assert len(events(world.a.tenant, "item.updated")) == 2
    with tenant_context(world.a.tenant):
        assert Item.objects.get(pk=world.a.item.pk).is_active is True  # never deleted


def test_deactivate_a_supplier(world: World) -> None:
    assert world.a.supplier is not None
    response = client(world.a).patch(
        url("supplier-detail", pk=world.a.supplier.pk), {"is_active": False}, format="json"
    )
    assert response.status_code == 200 and body(response)["is_active"] is False
    assert len(events(world.a.tenant, "supplier.updated")) == 1


def test_items_and_suppliers_cannot_be_deleted(world: World) -> None:
    assert world.a.item is not None and world.a.supplier is not None
    before = event_count(world.a.tenant)
    for name, obj in (("item-detail", world.a.item), ("supplier-detail", world.a.supplier)):
        response = client(world.a).delete(url(name, pk=obj.pk))
        assert response.status_code == 405 and body(response)["code"] == "method_not_allowed"
    with tenant_context(world.a.tenant):
        assert Item.objects.count() == 1 and Supplier.objects.count() == 1
    assert event_count(world.a.tenant) == before


def test_put_needs_every_required_field_and_patch_does_not(world: World) -> None:
    assert world.a.item is not None
    c = client(world.a)
    detail = url("item-detail", pk=world.a.item.pk)
    assert c.put(detail, {"name": "only"}, format="json").status_code == 400
    assert c.patch(detail, {"name": "only"}, format="json").status_code == 200


def test_an_update_that_changes_nothing_writes_no_event(world: World) -> None:
    assert world.a.item is not None
    before = event_count(world.a.tenant)
    response = client(world.a).patch(
        url("item-detail", pk=world.a.item.pk), {"name": world.a.item.name}, format="json"
    )
    assert response.status_code == 200 and event_count(world.a.tenant) == before


def test_update_records_exactly_the_changed_fields(world: World) -> None:
    assert world.a.item is not None
    response = client(world.a, "buyer").patch(
        url("item-detail", pk=world.a.item.pk),
        {"name": "Renamed", "stock_unit": "bag"},
        format="json",
    )
    assert response.status_code == 200
    (event,) = events(world.a.tenant, "item.updated")
    assert event.actor_id == world.a.users["buyer"].pk
    assert event.payload["changes"] == {
        "name": {"old": world.a.item.name, "new": "Renamed"},
        "stock_unit": {"old": "unit", "new": "bag"},
    }


def test_supplier_and_item_of_a_part_cannot_change_but_the_numbers_can(world: World) -> None:
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item)
    other_item = mk_item(world.a.tenant, "OTHER")
    c = client(world.a)
    detail = url("supplierpart-detail", pk=part.pk)
    moved = c.patch(detail, {"item": other_item.pk}, format="json")
    assert moved.status_code == 400
    assert body(moved)["errors"]["item"][0]["code"] == "immutable"
    same = c.put(detail, part_body(supplier, item, moq=4), format="json")
    assert same.status_code == 200 and body(same)["moq"] == "4.000"
    (event,) = events(world.a.tenant, "supplierpart.updated")
    assert set(event.payload["changes"]) == {
        "moq",
        "pack_size",
        "lead_time_days",
        "unit_cost",
    }
    assert event.payload["changes"]["unit_cost"] == {"old": "1.5000", "new": "3.2500"}


def test_cross_tenant_write_attempts_change_nothing_and_audit_nothing(world: World) -> None:
    foreign_supplier, foreign_item = b_pair(world)
    before = (event_count(world.a.tenant), event_count(world.b.tenant))
    c = client(world.a)
    detail = url("item-detail", pk=foreign_item.pk)
    assert c.patch(detail, {"name": "x"}, format="json").status_code == 404
    assert c.put(detail, ITEM, format="json").status_code == 404
    assert c.delete(detail).status_code == 405
    part = mk_part(world.b.tenant, foreign_supplier, foreign_item)
    assert c.delete(url("supplierpart-detail", pk=part.pk)).status_code == 405
    assert (
        c.patch(
            url("supplierpart-detail", pk=part.pk), {"is_active": False}, format="json"
        ).status_code
        == 404
    )
    assert (event_count(world.a.tenant), event_count(world.b.tenant)) == before
    with tenant_context(world.b.tenant):
        assert SupplierPart.objects.filter(pk=part.pk).exists()


# ---- supplier parts are deactivated, never deleted ---------------------------------------------


def _purchase_for(side: Side, part: SupplierPart) -> Purchase:
    assert side.location is not None
    with tenant_context(side.tenant):
        purchase: Purchase = Purchase.objects.create(
            supplier=part.supplier,
            item=part.item,
            supplier_part=part,
            location=side.location,
            ordered_date="2026-01-02",
            quantity=5,
            unit_cost="1.5000",
        )
        return purchase


@pytest.mark.parametrize("role", [r.value for r in Role])
def test_a_supplier_part_cannot_be_deleted_by_anyone(world: World, role: str) -> None:
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item)
    before = event_count(world.a.tenant)
    response = client(world.a, role).delete(url("supplierpart-detail", pk=part.pk))
    assert response.status_code == (405 if role in ("admin", "buyer") else 403)
    if response.status_code == 405:
        assert body(response)["code"] == "method_not_allowed"
    with tenant_context(world.a.tenant):
        assert SupplierPart.objects.filter(pk=part.pk).exists()
    assert event_count(world.a.tenant) == before
    assert events(world.a.tenant, "supplierpart.deleted") == []


def test_deactivate_and_reactivate_a_supplier_part_with_purchases(world: World) -> None:
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item)
    _purchase_for(world.a, part)
    c = client(world.a, "buyer")
    detail = url("supplierpart-detail", pk=part.pk)
    assert body(c.get(detail))["is_active"] is True
    off = c.patch(detail, {"is_active": False}, format="json")
    assert off.status_code == 200 and body(off)["is_active"] is False
    (event,) = events(world.a.tenant, "supplierpart.updated")
    assert event.actor_id == world.a.users["buyer"].pk
    assert event.payload == {"changes": {"is_active": {"old": True, "new": False}}}
    assert c.get(url("supplierpart-list") + "?is_active=false").json()["count"] == 1
    assert c.get(url("supplierpart-list") + "?is_active=true").json()["count"] == 0
    on = c.patch(detail, {"is_active": True}, format="json")
    assert on.status_code == 200 and body(on)["is_active"] is True
    assert len(events(world.a.tenant, "supplierpart.updated")) == 2
    with tenant_context(world.a.tenant):
        assert SupplierPart.objects.get(pk=part.pk).purchases.count() == 1  # still referenced


# ---- parts need an active item and supplier (owner decisions 2026-12-23) ---------------------


def _deactivate(side: Side, model: Any, pk: int) -> None:
    with tenant_context(side.tenant):
        model.objects.filter(pk=pk).update(is_active=False)


@pytest.mark.parametrize(
    ("which", "field", "code", "es_word"),
    [
        ("item", "item", "item_inactive", "artículo"),
        ("supplier", "supplier", "supplier_inactive", "proveedor"),
    ],
)
def test_a_new_supplier_part_on_an_inactive_item_or_supplier_is_refused(
    world: World, which: str, field: str, code: str, es_word: str
) -> None:
    supplier, item = a_pair(world)
    _deactivate(
        world.a, Item if which == "item" else Supplier, (item if which == "item" else supplier).pk
    )
    before = event_count(world.a.tenant)
    c = client(world.a)
    response = c.post(url("supplierpart-list"), part_body(supplier, item), format="json", **ES)
    error = body(response)["errors"][field][0]
    assert response.status_code == 400 and error["code"] == code
    assert "inactivo" in error["message"] and es_word in error["message"]
    en = body(c.post(url("supplierpart-list"), part_body(supplier, item), format="json", **EN))
    assert "new supplier parts cannot use it" in en["errors"][field][0]["message"]
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert SupplierPart.objects.count() == 0


def test_both_inactive_reports_both_and_another_tenant_is_unaffected(world: World) -> None:
    supplier, item = a_pair(world)
    _deactivate(world.a, Item, item.pk)
    _deactivate(world.a, Supplier, supplier.pk)
    errors = body(
        client(world.a).post(url("supplierpart-list"), part_body(supplier, item), format="json")
    )["errors"]
    assert errors["item"][0]["code"] == "item_inactive"
    assert errors["supplier"][0]["code"] == "supplier_inactive"
    b_supplier, b_item = b_pair(world)
    assert (
        client(world.b)
        .post(url("supplierpart-list"), part_body(b_supplier, b_item), format="json")
        .status_code
        == 201
    )


def test_an_existing_part_on_an_inactive_parent_can_still_be_edited_and_deactivated(
    world: World,
) -> None:
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item)
    _deactivate(world.a, Item, item.pk)
    _deactivate(world.a, Supplier, supplier.pk)
    c = client(world.a)
    detail = url("supplierpart-detail", pk=part.pk)
    edited = c.patch(detail, {"unit_cost": "9.0000", "lead_time_days": 3}, format="json")
    assert edited.status_code == 200 and body(edited)["unit_cost"] == "9.0000"
    assert c.patch(detail, {"is_active": False}, format="json").status_code == 200
    again = c.put(detail, part_body(supplier, item, moq=2, is_active=False), format="json")
    assert again.status_code == 200  # a full PUT that keeps it inactive is not a reactivation


@pytest.mark.parametrize("which", ["item", "supplier"])
def test_reactivating_a_part_whose_item_or_supplier_is_inactive_is_refused(
    world: World, which: str
) -> None:
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item, is_active=False)
    _deactivate(
        world.a, Item if which == "item" else Supplier, (item if which == "item" else supplier).pk
    )
    before = event_count(world.a.tenant)
    response = client(world.a).patch(
        url("supplierpart-detail", pk=part.pk), {"is_active": True}, format="json", **ES
    )
    error = body(response)["errors"]["is_active"][0]
    assert response.status_code == 400 and error["code"] == f"{which}_inactive"
    assert "reactivar" in error["message"]
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert SupplierPart.objects.get(pk=part.pk).is_active is False


def test_reactivating_works_once_the_parents_are_active(world: World) -> None:
    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item, is_active=False)
    response = client(world.a).patch(
        url("supplierpart-detail", pk=part.pk), {"is_active": True}, format="json"
    )
    assert response.status_code == 200 and body(response)["is_active"] is True


# ---- audit atomicity --------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["create", "update"])
def test_if_the_audit_event_fails_the_mutation_does_not_happen(
    world: World, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from catalog import views

    supplier, item = a_pair(world)
    part = mk_part(world.a.tenant, supplier, item)

    def fail(**kwargs: Any) -> None:
        raise RuntimeError("audit down")

    for name in ("record_created", "record_updated"):
        monkeypatch.setattr(views, name, fail)
    c = client(world.a)
    with pytest.raises(RuntimeError, match="audit down"):
        if operation == "create":
            c.post(url("item-list"), ITEM, format="json")
        else:
            c.patch(url("supplierpart-detail", pk=part.pk), {"moq": 9}, format="json")
    with tenant_context(world.a.tenant):
        assert not Item.objects.filter(sku="A-1").exists()
        assert SupplierPart.objects.get(pk=part.pk).moq == 1


def test_audit_payloads_stay_under_the_cap_with_maximum_length_values(world: World) -> None:
    payload = {
        "sku": "s" * 100,
        "name": "n" * 200,
        "stock_unit": "unit",
        "net_content_quantity": "999999999.999",
        "net_content_unit": "fl_oz",
    }
    assert client(world.a).post(url("item-list"), payload, format="json").status_code == 201
    assert len(events(world.a.tenant, "item.created")) == 1


# ---- pagination -------------------------------------------------------------------------------


def seed_items(tenant: Tenant, n: int, **kwargs: Any) -> list[Item]:
    return [mk_item(tenant, f"P-{i:03d}", **kwargs) for i in range(n)]


def test_default_page_size_is_25_and_pages_link_up(world: World) -> None:
    seed_items(world.a.tenant, 30)  # plus the one the world created: 31
    c = client(world.a)
    page1 = body(c.get(url("item-list")))
    assert page1["count"] == 31 and len(page1["results"]) == 25
    assert page1["previous"] is None and "page=2" in page1["next"]
    page2 = body(c.get(url("item-list") + "?page=2"))
    assert len(page2["results"]) == 6 and page2["next"] is None
    assert page2["previous"].endswith("/api/items/")  # page 1 is the bare URL


@pytest.mark.parametrize("size", [1, 10, 100])
def test_explicit_page_size(world: World, size: int) -> None:
    seed_items(world.a.tenant, 12)
    data = body(client(world.a).get(url("item-list") + f"?page_size={size}"))
    assert len(data["results"]) == min(size, 13)


@pytest.mark.parametrize("size", ["101", "1000", "0", "-1", "abc", "1.5", "", " 5", "5 ", "1e1"])
def test_a_bad_page_size_is_a_400_never_a_silent_default(world: World, size: str) -> None:
    response = client(world.a).get(url("item-list"), {"page_size": size})
    assert response.status_code == 400
    data = body(response)
    assert data["code"] == "invalid_page_size" and data["param"] == "page_size"


@pytest.mark.parametrize("page", ["0", "-1", "abc", "last", "99", "1.5", "", "9" * 12])
def test_a_bad_page_is_a_400(world: World, page: str) -> None:
    response = client(world.a).get(url("item-list"), {"page": page})
    assert response.status_code == 400 and body(response)["code"] == "invalid_page"


def test_an_empty_list_is_page_one_with_no_results(world: World) -> None:
    data = body(client(world.a).get(url("supplierpart-list")))
    assert data == {"count": 0, "next": None, "previous": None, "results": []}
    assert client(world.a).get(url("supplierpart-list") + "?page=2").status_code == 400


def test_ordering_is_stable_across_pages_even_with_equal_sort_keys(world: World) -> None:
    seed_items(world.a.tenant, 20, stock_unit="bag")
    c = client(world.a)
    for ordering in ("stock_unit", "-stock_unit", "-is_active", ""):
        seen: list[int] = []
        page = 1
        while True:
            query = {"page_size": 7, "page": page, **({"ordering": ordering} if ordering else {})}
            data = body(c.get(url("item-list"), query))
            seen += [r["id"] for r in data["results"]]
            if data["next"] is None:
                break
            page += 1
        assert len(seen) == len(set(seen)) == 21, ordering


# ---- search, ordering, filters ----------------------------------------------------------------


def test_search_items_by_sku_and_name_case_insensitively(world: World) -> None:
    mk_item(world.a.tenant, "BOLT-10", name="Hex bolt")
    mk_item(world.a.tenant, "NUT-10", name="Hex nut")
    c = client(world.a)
    assert {r["sku"] for r in body(c.get(url("item-list"), {"search": "hex"}))["results"]} == {
        "BOLT-10",
        "NUT-10",
    }
    assert [r["sku"] for r in body(c.get(url("item-list"), {"search": "bolt-10"}))["results"]] == [
        "BOLT-10"
    ]
    assert body(c.get(url("item-list"), {"search": "zzz"}))["count"] == 0
    both = body(c.get(url("item-list"), {"search": "hex nut"}))
    assert [r["sku"] for r in both["results"]] == ["NUT-10"]  # every word must match


def test_search_never_crosses_tenants(world: World) -> None:
    mk_item(world.b.tenant, "ONLY-B", name="b-secret")
    assert body(client(world.a).get(url("item-list"), {"search": "b-secret"}))["count"] == 0
    assert body(client(world.b).get(url("item-list"), {"search": "b-secret"}))["count"] == 1


def test_search_supplier_parts_by_item_and_supplier(world: World) -> None:
    supplier, _ = a_pair(world)
    other_supplier = mk_supplier(world.a.tenant, "Globex")
    bolt, nut = mk_item(world.a.tenant, "BOLT"), mk_item(world.a.tenant, "NUT")
    mk_part(world.a.tenant, supplier, bolt)
    mk_part(world.a.tenant, other_supplier, nut)
    c = client(world.a)
    assert body(c.get(url("supplierpart-list"), {"search": "globex"}))["count"] == 1
    assert body(c.get(url("supplierpart-list"), {"search": "bolt"}))["count"] == 1


def test_search_text_is_bounded(world: World) -> None:
    response = client(world.a).get(url("item-list"), {"search": "x" * 101})
    assert response.status_code == 400 and body(response)["code"] == "invalid_search"
    response = client(world.a).get(url("item-list"), {"search": "a b c d e f"})
    assert response.status_code == 400 and body(response)["code"] == "invalid_search"


def test_ordering_ascending_descending_and_multiple(world: World) -> None:
    for sku, name in (("B", "x"), ("A", "y"), ("C", "x")):
        mk_item(world.a.tenant, sku, name=name)
    c = client(world.a)

    def skus(**params: str) -> list[str]:
        return [r["sku"] for r in body(c.get(url("item-list"), params))["results"]]

    def mine(**params: str) -> list[str]:
        return [s for s in skus(**params) if s in {"A", "B", "C"}]

    assert mine(ordering="sku") == ["A", "B", "C"]
    assert mine(ordering="-sku") == ["C", "B", "A"]
    assert mine(ordering="name,-sku") == ["C", "B", "A"]  # x: C, B then y: A
    assert skus() == sorted(skus())  # default: by sku


@pytest.mark.parametrize(
    "ordering", ["password", "tenant", "-", "sku,", ",sku", "a,b,c,d", "sku;id"]
)
def test_an_unknown_ordering_is_a_400(world: World, ordering: str) -> None:
    response = client(world.a).get(url("item-list"), {"ordering": ordering})
    assert response.status_code == 400 and body(response)["code"] == "invalid_ordering"


def test_supplier_part_ordering_by_joined_names(world: World) -> None:
    for sku, supplier_name in (("Z", "Alpha"), ("A", "Omega")):
        supplier = mk_supplier(world.a.tenant, supplier_name)
        mk_part(world.a.tenant, supplier, mk_item(world.a.tenant, sku))
    c = client(world.a)
    by_item = body(c.get(url("supplierpart-list"), {"ordering": "item_sku"}))["results"]
    assert [r["item_sku"] for r in by_item] == ["A", "Z"]
    by_supplier = body(c.get(url("supplierpart-list"), {"ordering": "-supplier_name"}))["results"]
    assert [r["supplier_name"] for r in by_supplier] == ["Omega", "Alpha"]
    assert c.get(url("supplierpart-list"), {"ordering": "item__sku"}).status_code == 400


@pytest.mark.parametrize("raw", ["true", "1", "false", "0"])
def test_is_active_filter_accepts_true_false_1_0(world: World, raw: str) -> None:
    mk_item(world.a.tenant, "OFF", is_active=False)  # the world's own item is active
    data = body(client(world.a).get(url("item-list"), {"is_active": raw}))
    assert data["count"] == 1
    assert all(r["is_active"] is (raw in ("true", "1")) for r in data["results"])


@pytest.mark.parametrize("raw", ["yes", "True", "TRUE", "", "2", "null"])
def test_a_bad_is_active_filter_is_a_400(world: World, raw: str) -> None:
    response = client(world.a).get(url("supplier-list"), {"is_active": raw})
    assert response.status_code == 400 and body(response)["code"] == "invalid_filter"


def test_supplier_part_filters_by_supplier_and_item(world: World) -> None:
    supplier, item = a_pair(world)
    foreign_supplier, _ = b_pair(world)
    second_supplier = mk_supplier(world.a.tenant, "Second")
    other_item = mk_item(world.a.tenant, "OTHER")
    mk_part(world.a.tenant, supplier, item)
    mk_part(world.a.tenant, second_supplier, item)
    mk_part(world.a.tenant, supplier, other_item)
    c = client(world.a)
    assert body(c.get(url("supplierpart-list"), {"supplier": supplier.pk}))["count"] == 2
    assert body(c.get(url("supplierpart-list"), {"item": item.pk}))["count"] == 2
    both = {"supplier": supplier.pk, "item": item.pk}
    assert body(c.get(url("supplierpart-list"), both))["count"] == 1
    # another tenant's id and a missing id look the same: an empty list, no error, no oracle
    foreign = body(c.get(url("supplierpart-list"), {"supplier": foreign_supplier.pk}))
    missing = body(c.get(url("supplierpart-list"), {"supplier": 10**9}))
    assert foreign == missing == {"count": 0, "next": None, "previous": None, "results": []}
    for bad in ("abc", "0", "-1", "1.5", "9" * 19):
        assert c.get(url("supplierpart-list"), {"supplier": bad}).status_code == 400


@pytest.mark.parametrize("param", ["tenant", "tenant_id", "limit", "offset", "q", "typo"])
def test_an_unknown_query_parameter_is_a_400(world: World, param: str) -> None:
    response = client(world.a).get(url("item-list"), {param: "x"})
    assert response.status_code == 400
    assert body(response)["code"] == "unknown_parameter" and body(response)["param"] == param


def test_the_format_override_is_not_a_way_around_the_parameter_check(world: World) -> None:
    c = client(world.a)
    assert c.get(url("item-list"), {"format": "json"}).status_code == 400
    assert c.get(url("item-list"), {"format": "xml"}).status_code == 404  # JSON is the only format


def test_filter_parameters_are_per_resource(world: World) -> None:
    assert client(world.a).get(url("item-list"), {"supplier": 1}).status_code == 400
    assert client(world.a).get(url("supplier-list"), {"item": 1}).status_code == 400


# ---- locations --------------------------------------------------------------------------------


def test_locations_are_read_only_and_there_is_one_default(world: World) -> None:
    c = client(world.a)
    data = body(c.get(url("location-list")))
    assert data["count"] == 1
    assert data["results"][0]["code"] == "MAIN" and data["results"][0]["is_default"] is True
    assert set(data["results"][0]) == {"id", "code", "name", "is_default"}
    before = event_count(world.a.tenant)
    for method in ("post", "put", "patch", "delete"):
        response = getattr(c, method)(url("location-list"), {"code": "X"}, format="json")
        assert response.status_code == 405, method
    assert event_count(world.a.tenant) == before
    with tenant_context(world.a.tenant):
        assert Location.objects.count() == 1


def test_location_list_shows_only_the_callers_tenant(world: World) -> None:
    other = body(client(world.b).get(url("location-list")))["results"][0]["id"]
    mine = body(client(world.a).get(url("location-list")))["results"][0]["id"]
    assert other != mine
    with tenant_context(world.a.tenant):
        assert not Location.objects.filter(pk=other).exists()


def test_there_is_no_location_detail_route() -> None:
    names = {r.name for r in enumerate_routes("config.urls")}
    assert "catalog:location-detail" not in names


# ---- misc contract ----------------------------------------------------------------------------


def test_head_and_options_work_and_are_json(world: World) -> None:
    c = client(world.a)
    head = c.head(url("item-list"))
    assert head.status_code == 200 and head["Content-Type"].startswith("application/json")
    assert c.options(url("item-list")).status_code == 200


def test_every_error_body_has_code_and_detail(world: World) -> None:
    c = client(world.a)
    responses = [
        c.get(url("item-list"), {"page": "x"}),
        c.get("/api/items/0/"),
        c.delete(url("item-list")),
        c.post(url("item-list"), {}, format="json"),
        client(world.a, "viewer").post(url("item-list"), ITEM, format="json"),
        APIClient().get(url("item-list")),
    ]
    for response in responses:
        data = body(response)
        assert response.status_code >= 400 and data["code"] and data["detail"], data


def test_responses_for_two_tenants_differ_only_in_their_own_rows(world: World) -> None:
    mk_item(world.a.tenant, "ONLY-A")
    a = {r["sku"] for r in body(client(world.a).get(url("item-list")))["results"]}
    b = {r["sku"] for r in body(client(world.b).get(url("item-list")))["results"]}
    assert "ONLY-A" in a and "ONLY-A" not in b and a.isdisjoint(b)


# ---- i18n -------------------------------------------------------------------------------------


def test_validation_messages_are_in_the_requested_language(world: World) -> None:
    c = client(world.a)
    assert c.post(url("item-list"), ITEM, format="json").status_code == 201
    es = body(c.post(url("item-list"), ITEM, format="json", **ES))
    en = body(c.post(url("item-list"), ITEM, format="json", **EN))
    assert es["errors"]["sku"][0]["message"] == "Ya existe un artículo con este SKU."
    assert en["errors"]["sku"][0]["message"] == "An item with this SKU already exists."
    assert es["code"] == en["code"] == "invalid_request"
    assert es["errors"]["sku"][0]["code"] == en["errors"]["sku"][0]["code"] == "unique"
    assert es["detail"] != en["detail"]


@pytest.mark.parametrize(
    ("path", "params", "es_text", "en_text"),
    [
        ("/api/items/999999999/", {}, "No se encontró el objeto.", "The object was not found."),
        (
            "/api/items/",
            {"page_size": 500},
            "El tamaño de página debe ser un número entero entre 1 y 100.",
            "The page size must be a whole number between 1 and 100.",
        ),
        (
            "/api/items/",
            {"nope": 1},
            "Parámetro de consulta desconocido: nope.",
            "Unknown query parameter: nope.",
        ),
        (
            "/api/items/",
            {"ordering": "x"},
            "El orden no es válido para esta lista.",
            "The ordering is not valid for this list.",
        ),
        (
            "/api/items/",
            {"is_active": "maybe"},
            "El filtro is_active debe ser true o false.",
            "The filter is_active must be true or false.",
        ),
        (
            "/api/suppliers/",
            {"search": "x" * 101},
            "El texto de búsqueda es demasiado largo.",
            "The search text is too long.",
        ),
        ("/api/items/", {"page": 7}, "La página no existe.", "The page does not exist."),
    ],
)
def test_error_details_are_translated(
    world: World, path: str, params: dict[str, Any], es_text: str, en_text: str
) -> None:
    c = client(world.a)
    assert body(c.get(path, params, **ES))["detail"] == es_text
    assert body(c.get(path, params, **EN))["detail"] == en_text


def test_unit_and_field_errors_are_translated(world: World) -> None:
    supplier, item = a_pair(world)
    c = client(world.a)
    bad_unit = body(c.post(url("item-list"), {**ITEM, "stock_unit": "kilo"}, format="json", **ES))
    assert bad_unit["errors"]["stock_unit"][0]["code"] == "invalid_choice"
    assert (
        "Esta no es una unidad permitida. Códigos permitidos: g, kg"
        in (bad_unit["errors"]["stock_unit"][0]["message"])
    )
    assert "kilo" not in bad_unit["errors"]["stock_unit"][0]["message"]  # never echoed
    unknown = body(c.post(url("item-list"), {**ITEM, "x": 1}, format="json", **ES))
    assert unknown["errors"]["x"][0]["message"] == "Campo desconocido."
    unknown_en = body(c.post(url("item-list"), {**ITEM, "x": 1}, format="json", **EN))
    assert unknown_en["errors"]["x"][0]["message"] == "Unknown field."
    other = mk_item(world.a.tenant, "M")
    money = body(
        c.post(
            url("supplierpart-list"), part_body(supplier, other, unit_cost=1.5), format="json", **ES
        )
    )
    assert "texto" in money["errors"]["unit_cost"][0]["message"]
    missing = body(
        c.post(
            url("supplierpart-list"),
            {**part_body(supplier, other), "item": 10**9},
            format="json",
            **ES,
        )
    )
    assert missing["errors"]["item"][0]["message"] == "El objeto seleccionado no existe."


def test_no_user_facing_string_is_missing_from_either_catalogue() -> None:
    """Every gettext literal in catalog/ is in both .po files (also pinned by
    tests/test_auth_settings_and_i18n.py, which scans catalog/*.py)."""
    import ast
    from pathlib import Path

    from tests.i18n_tools import LOCALE_DIR, is_translated, parse_po

    root = Path(__file__).resolve().parent.parent / "catalog"
    literals: set[str] = set()
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"_", "gettext", "gettext_lazy"}
            ):
                assert isinstance(node.args[0], ast.Constant)
                literals.add(str(node.args[0].value))
    assert len(literals) >= 19
    for lang in ("en", "es"):
        po = parse_po((LOCALE_DIR / lang / "LC_MESSAGES" / "django.po").read_text("utf-8"))
        assert [s for s in sorted(literals) if not is_translated(po.get(s))] == [], lang


def test_unicode_letters_and_accents_are_still_accepted(world: World) -> None:
    payload = {"sku": "ÑU-1", "name": "Tornillo ñandú 螺丝", "stock_unit": "unit"}
    assert client(world.a).post(url("item-list"), payload, format="json").status_code == 201


def test_a_text_field_never_changes_value(world: World) -> None:
    response = client(world.a).post(url("item-list"), {**ITEM, "sku": "1.50"}, format="json")
    assert body(response)["sku"] == "1.50"


def test_permission_instances_are_built_once() -> None:
    from catalog import views

    first = views.ItemViewSet()
    first.request = type("R", (), {"method": "GET"})()
    second = views.SupplierViewSet()
    second.request = type("R", (), {"method": "GET"})()
    assert first.get_permissions()[0] is second.get_permissions()[0]
    assert type(first.get_permissions()[0]) is views.CAN_VIEW
