"""S2-21: the controlled list of units, net content, supplier pack unit and its labels."""

from __future__ import annotations

import importlib
import threading
from decimal import Decimal
from typing import Any

import pytest
from catalog.models import Item, SupplierPart
from catalog.units import (
    ALL_CODES,
    NET_CONTENT_CODES,
    PACKAGING_CODES,
    UNITS,
    UnitCode,
    UnitKind,
    net_content_label,
    pack_label,
)
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import translation
from rest_framework.test import APIClient
from tenants.context import tenant_context

from tests.harness.world import World
from tests.test_catalog_api import (
    ES,
    ITEM,
    body,
    client,
    mk_item,
    mk_part,
    part_body,
    url,
)

# ---- the list itself --------------------------------------------------------------------------


def test_every_code_has_exactly_one_definition_and_a_known_kind() -> None:
    assert set(UNITS) == {c.value for c in UnitCode} == set(ALL_CODES)
    assert len(ALL_CODES) == len(set(ALL_CODES))
    for code, unit in UNITS.items():
        assert code == code.lower() and code.isascii() and len(code) <= 20
        assert unit.code == code and isinstance(unit.kind, UnitKind)
    assert set(NET_CONTENT_CODES) == {"g", "kg", "oz", "lb", "ml", "l", "fl_oz", "gal"}
    assert set(PACKAGING_CODES) == {
        "bag",
        "sack",
        "box",
        "bottle",
        "can",
        "pack",
        "bar",
        "jar",
        "pallet",
    }
    assert {u.kind for u in UNITS.values()} == set(UnitKind)


@pytest.mark.parametrize("lang", ["en", "es"])
def test_every_unit_has_a_translated_singular_plural_and_abbreviation(lang: str) -> None:
    with translation.override(lang):
        for unit in UNITS.values():
            singular, plural = unit.name(1), unit.name(2)
            assert singular and plural and singular != plural, unit.code
            assert unit.label_abbreviation()
        # a unit that is its own abbreviation (packaging) uses the singular name
        assert UNITS["box"].label_abbreviation() == UNITS["box"].name(1)


@pytest.mark.parametrize(
    ("lang", "quantity", "stock", "pack", "expected"),
    [
        ("en", 10, "bag", "box", "10 bags per box"),
        ("en", 1, "bag", "box", "1 bag per box"),
        ("en", 12, "bottle", "pallet", "12 bottles per pallet"),
        ("es", 10, "bag", "box", "10 bolsas por caja"),
        ("es", 1, "bag", "box", "1 bolsa por caja"),
        ("es", 24, "can", "pack", "24 latas por paquete"),
        ("es", 40, "sack", "pallet", "40 sacos por palé"),
        ("es", 6, "unit", "box", "6 unidades por caja"),
        # fractions keep their decimals and take the plural; stored scale does not show
        ("en", "2.500", "bag", "box", "2.5 bags per box"),
        ("en", "0.5", "bag", "box", "0.5 bags per box"),
        ("en", "1.000", "bag", "box", "1 bag per box"),
        ("en", "1.001", "bag", "box", "1.001 bags per box"),
        ("en", "1000.000", "can", "pallet", "1000 cans per pallet"),
        ("en", "99999999999.999", "g", "pack", "99999999999.999 grams per pack"),
        ("es", "2.5", "kg", "sack", "2.5 kilogramos por saco"),
        ("es", "1.000", "bag", "box", "1 bolsa por caja"),
    ],
)
def test_pack_label_has_correct_plurals(
    lang: str, quantity: int | str, stock: str, pack: str, expected: str
) -> None:
    with translation.override(lang):
        assert pack_label(Decimal(quantity), stock, pack) == expected


@pytest.mark.parametrize(
    ("lang", "quantity", "unit", "expected"),
    [
        ("en", "5.000", "lb", "5 lb"),
        ("en", "1.500", "l", "1.5 L"),
        ("en", "0.250", "kg", "0.25 kg"),
        ("en", "500", "ml", "500 mL"),
        ("es", "12", "fl_oz", "12 fl oz"),
        ("es", "100.000", "g", "100 g"),
    ],
)
def test_net_content_label(lang: str, quantity: str, unit: str, expected: str) -> None:
    with translation.override(lang):
        assert net_content_label(Decimal(quantity), unit) == expected


# ---- GET /api/units/ --------------------------------------------------------------------------


def test_units_endpoint_lists_the_whole_list_in_the_request_language(world: World) -> None:
    c = client(world.a, "viewer")
    en = body(c.get(url("unit-list"), HTTP_ACCEPT_LANGUAGE="en"))["results"]
    es = body(c.get(url("unit-list"), **ES))["results"]
    assert [u["code"] for u in en] == [u["code"] for u in es] == list(ALL_CODES)
    assert {u["kind"] for u in en} == {"weight", "volume", "count", "packaging"}
    by_code = {u["code"]: u for u in es}
    assert by_code["bag"] == {
        "code": "bag",
        "kind": "packaging",
        "name": "bolsa",
        "name_plural": "bolsas",
        "abbreviation": "bolsa",
    }
    assert {u["code"]: u["name"] for u in en}["lb"] == "pound"
    assert {u["code"]: u["abbreviation"] for u in en}["lb"] == "lb"


def test_units_endpoint_is_the_same_for_every_tenant_and_needs_a_member(world: World) -> None:
    a = body(client(world.a).get(url("unit-list")))
    b = body(client(world.b).get(url("unit-list")))
    assert a == b
    for caller in (APIClient(), World.client_for(world.no_membership)):
        assert caller.get(url("unit-list")).status_code in (401, 403)


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_units_endpoint_is_read_only(world: World, method: str) -> None:
    assert getattr(client(world.a), method)(url("unit-list"), {}, format="json").status_code == 405


# ---- items: stock unit and net content --------------------------------------------------------


def test_create_item_with_net_content_and_labels(world: World) -> None:
    payload = {
        **ITEM,
        "name": "Arroz selecto 5 lb",
        "stock_unit": "bag",
        "net_content_quantity": "5",
        "net_content_unit": "lb",
    }
    es = client(world.a).post(url("item-list"), payload, format="json", **ES)
    assert es.status_code == 201
    data = body(es)
    assert data["net_content_quantity"] == "5.000" and data["net_content_unit"] == "lb"
    assert data["net_content_label"] == "5 lb" and data["stock_unit"] == "bag"
    with tenant_context(world.a.tenant):
        item = Item.objects.get(pk=data["id"])
        assert item.net_content_quantity == Decimal("5.000")


def test_net_content_patch_merges_with_the_stored_row(world: World) -> None:
    assert world.a.item is not None
    c = client(world.a)
    detail = url("item-detail", pk=world.a.item.pk)
    both = c.patch(detail, {"net_content_quantity": "2.5", "net_content_unit": "kg"}, format="json")
    assert both.status_code == 200
    # only the quantity: the stored unit stays, so the row stays complete
    only_quantity = c.patch(detail, {"net_content_quantity": "3"}, format="json")
    assert only_quantity.status_code == 200 and body(only_quantity)["net_content_label"] == "3 kg"
    # clearing one side only is refused; clearing both is allowed
    half = c.patch(detail, {"net_content_unit": None}, format="json")
    assert half.status_code == 400
    assert body(half)["errors"]["net_content_quantity"][0]["code"] == "net_content_incomplete"
    cleared = c.patch(
        detail, {"net_content_quantity": None, "net_content_unit": None}, format="json"
    )
    assert cleared.status_code == 200 and body(cleared)["net_content_label"] is None
    with tenant_context(world.a.tenant):
        row = Item.objects.get(pk=world.a.item.pk)
        assert (row.net_content_quantity, row.net_content_unit) == (None, None)


def test_an_unknown_unit_error_lists_codes_and_does_not_echo_the_value(world: World) -> None:
    response = client(world.a).post(
        url("item-list"), {**ITEM, "stock_unit": "Kilogramos"}, format="json"
    )
    error = body(response)["errors"]["stock_unit"][0]
    assert error["code"] == "invalid_choice"
    assert "Kilogramos" not in error["message"] and "kg" in error["message"]


def test_filter_and_order_items_by_stock_unit(world: World) -> None:
    mk_item(world.a.tenant, "B-1", stock_unit="bag")
    mk_item(world.a.tenant, "B-2", stock_unit="bag")
    mk_item(world.a.tenant, "K-1", stock_unit="kg")
    c = client(world.a)
    bags = body(c.get(url("item-list") + "?stock_unit=bag"))
    assert {r["sku"] for r in bags["results"]} == {"B-1", "B-2"}
    ordered = body(c.get(url("item-list") + "?ordering=-stock_unit,sku"))["results"]
    assert [r["stock_unit"] for r in ordered] == sorted(
        (r["stock_unit"] for r in ordered), reverse=True
    )
    for bad in ("BAG", "kilo", "", "bag,kg"):
        response = c.get(url("item-list"), {"stock_unit": bad})
        assert response.status_code == 400 and body(response)["code"] == "invalid_filter", bad
    assert c.get(url("item-list") + "?unit_of_measure=bag").status_code == 400


# ---- supplier parts: pack unit and labels -----------------------------------------------------


def test_supplier_part_pack_unit_is_required_and_labelled(world: World) -> None:
    assert world.a.supplier is not None
    item = mk_item(world.a.tenant, "RICE", stock_unit="bag")
    c = client(world.a)
    payload = part_body(world.a.supplier, item, pack_size=10)
    del payload["pack_unit"]
    missing = c.post(url("supplierpart-list"), payload, format="json")
    assert body(missing)["errors"]["pack_unit"][0]["code"] == "required"
    payload["pack_unit"] = "box"
    created = c.post(url("supplierpart-list"), payload, format="json", **ES)
    assert created.status_code == 201
    data = body(created)
    assert data["pack_label"] == "10 bolsas por caja" and data["is_active"] is True
    assert data["item_stock_unit"] == "bag" and data["pack_unit"] == "box"
    english = body(c.get(url("supplierpart-detail", pk=data["id"]), HTTP_ACCEPT_LANGUAGE="en"))
    assert english["pack_label"] == "10 bags per box"


def test_supplier_part_filter_and_order_by_pack_unit_and_is_active(world: World) -> None:
    assert world.a.supplier is not None
    first = mk_item(world.a.tenant, "I-1")
    second = mk_item(world.a.tenant, "I-2")
    mk_part(world.a.tenant, world.a.supplier, first, pack_unit="pallet")
    mk_part(world.a.tenant, world.a.supplier, second, pack_unit="bag", is_active=False)
    c = client(world.a)
    inactive = body(c.get(url("supplierpart-list") + "?is_active=false"))
    assert [r["item_sku"] for r in inactive["results"]] == ["I-2"]
    ordered = body(c.get(url("supplierpart-list") + "?ordering=pack_unit"))["results"]
    assert [r["pack_unit"] for r in ordered] == ["bag", "pallet"]
    assert c.get(url("supplierpart-list") + "?is_active=maybe").status_code == 400


# ---- migration 0003 ---------------------------------------------------------------------------


class _FakeQuerySet:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def values_list(self, name: str, flat: bool = False) -> _FakeQuerySet:
        return _FakeQuerySet([{"v": r[name]} for r in self.rows])

    def distinct(self) -> _FakeQuerySet:
        return self

    def __iter__(self) -> Any:
        return iter(r["v"] for r in self.rows)

    def filter(self, **kw: Any) -> _FakeQuerySet:
        return _FakeQuerySet([r for r in self.rows if all(r[k] == v for k, v in kw.items())])

    def exclude(self, **kw: Any) -> _FakeQuerySet:
        return _FakeQuerySet([r for r in self.rows if not all(r[k] == v for k, v in kw.items())])

    def count(self) -> int:
        return len(self.rows)

    def update(self, **kw: Any) -> None:
        for row in self.rows:
            row.update(kw)


class _FakeApps:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        manager = _FakeQuerySet(rows)
        self.model = type("Item", (), {"_base_manager": manager})

    def get_model(self, app: str, name: str) -> Any:
        return self.model


MIGRATION = importlib.import_module("catalog.migrations.0003_convert_unit_of_measure_data")


def test_migration_maps_known_words_and_every_target_is_a_valid_code() -> None:
    assert set(MIGRATION.WORD_TO_CODE.values()) <= set(ALL_CODES)
    for word in (
        "unidad",
        "bolsa",
        "saco",
        "caja",
        "botella",
        "lata",
        "paquete",
        "barra",
        "frasco",
        "kg",
        "lb",
        "oz",
        "g",
        "l",
        "ml",
        "gal",
        "docena",
        "bag",
        "box",
        "bottle",
        "can",
        "jar",
        "dozen",
        "unit",
    ):
        assert word in MIGRATION.WORD_TO_CODE, word
    # words that are already codes map to themselves
    for code in ALL_CODES:
        assert MIGRATION.WORD_TO_CODE.get(code.replace("_", " "), code) == code or code == "fl_oz"


def test_migration_converts_rows_and_raises_on_an_unmapped_value(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [
        {"unit_of_measure": "Bolsa", "pack_size": 1},
        {"unit_of_measure": "kg", "pack_size": 6},
        {"unit_of_measure": "ea", "pack_size": 1},
    ]
    MIGRATION.convert(_FakeApps(rows), None)
    assert [r["unit_of_measure"] for r in rows] == ["bag", "kg", "unit"]
    assert "1 item(s) had an Item.pack_size other than 1" in capsys.readouterr().err
    rows = [
        {"unit_of_measure": "kg", "pack_size": 1},
        {"unit_of_measure": "yardas", "pack_size": 1},
        {"unit_of_measure": " kg", "pack_size": 1},
    ]
    with pytest.raises(RuntimeError) as exc:
        MIGRATION.convert(_FakeApps(rows), None)
    assert "'yardas'" in str(exc.value) and "' kg'" in str(exc.value)
    assert [r["unit_of_measure"] for r in rows] == ["kg", "yardas", " kg"]  # nothing changed


def test_the_units_url_is_reachable_by_name() -> None:
    assert reverse("catalog:unit-list") == "/api/units/"


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs PostgreSQL row locks; SQLite has none"
)
def test_creating_a_part_locks_its_item_and_supplier_against_a_racing_deactivation(
    transactional_audit_db: None,
) -> None:
    """While a part create has checked its parents, another connection cannot lock (and so
    cannot deactivate) them: the deactivation waits until the part is stored."""
    from catalog.models import Supplier
    from catalog.services import check_part_parents_active
    from tenants.models import Tenant

    tenant = Tenant.objects.create(name="Race2", slug="race2")
    with tenant_context(tenant):
        item = Item.objects.create(sku="R", name="r", stock_unit="unit")
        supplier = Supplier.objects.create(name="S")
    checked, release = threading.Event(), threading.Event()

    def create_part() -> None:
        try:
            with tenant_context(tenant), transaction.atomic():
                check_part_parents_active(item.pk, supplier.pk, reactivating=False)
                checked.set()
                release.wait(20)
        finally:
            connection.close()

    thread = threading.Thread(target=create_part)
    thread.start()
    try:
        assert checked.wait(20)
        # a child insert (a supplier part takes FOR KEY SHARE on item and supplier) is NOT blocked
        with tenant_context(tenant), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '3s'")
            SupplierPart.objects.create(
                supplier=supplier,
                item=item,
                pack_unit="box",
                lead_time_days=1,
                unit_cost="1",
            )
        # but a deactivation (FOR NO KEY UPDATE) of either parent still is
        for model, pk in ((Item, item.pk), (Supplier, supplier.pk)):
            with tenant_context(tenant), pytest.raises(DatabaseError), transaction.atomic():
                model.objects.select_for_update(nowait=True, no_key=True, of=("self",)).get(pk=pk)
    finally:
        release.set()
        thread.join(30)
    assert not thread.is_alive()
