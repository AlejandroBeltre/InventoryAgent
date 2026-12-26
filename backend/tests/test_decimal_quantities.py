"""S2-29: every quantity is an exact decimal with at most 3 decimals, never rounded, never a float.

Covers the API grammar on every quantity field, the model field on the write paths that skip
full_clean(), the database constraints by raw SQL, the audit payload, sums, and the migration in
both directions (PostgreSQL).
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from catalog.models import Item, Supplier, SupplierPart
from catalog.quantities import QUANTITY_MAX, QuantityField
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import F, IntegerField, Sum, Value
from django.db.models.functions import Cast
from django.urls import reverse
from history.models import Purchase, Sale, StockAdjustment, StockRecord
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import World
from tests.test_history_api import body, client, create, errors_of, event_count, events, good, url

MAX = str(QUANTITY_MAX)
POSTGRES = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="numeric(14,3) semantics of PostgreSQL"
)
# (kind, field): every quantity field of the API
FIELDS = [
    ("sale", "quantity"),
    ("purchase", "quantity"),
    ("stockrecord", "on_hand"),
    ("stockadjustment", "delta"),
    ("supplierpart", "moq"),
    ("supplierpart", "pack_size"),
]
MODELS: dict[str, Any] = {
    "sale": Sale,
    "purchase": Purchase,
    "stockrecord": StockRecord,
    "stockadjustment": StockAdjustment,
    "supplierpart": SupplierPart,
}


def send(world: World, kind: str, field: str, value: Any) -> Any:
    if kind != "supplierpart":
        payload = good(kind, world.a, **{field: value})
        return client(world.a).post(url(kind), payload, format="json")
    assert world.a.supplier is not None and world.a.item is not None
    payload = {
        "supplier": world.a.supplier.pk,
        "item": world.a.item.pk,
        "pack_unit": "box",
        "lead_time_days": 1,
        "unit_cost": "1",
        field: value,
    }
    return client(world.a).post(reverse("catalog:supplierpart-list"), payload, format="json")


# ---- API grammar ------------------------------------------------------------------------------


@pytest.mark.parametrize(("kind", "field"), FIELDS)
@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ("2.5", "2.500"),
        ("0.001", "0.001"),
        ("12", "12.000"),
        (7, "7.000"),  # a JSON integer is exact
        (3_000_000_000, "3000000000.000"),  # beyond the old integer range
        (MAX, MAX),
    ],
)
def test_a_decimal_round_trips_unchanged(
    world: World, kind: str, field: str, sent: Any, stored: str
) -> None:
    response = send(world, kind, field, sent)
    assert response.status_code == 201, body(response)
    assert body(response)[field] == stored  # a string, so JavaScript never rounds it
    with tenant_context(world.a.tenant):
        row = MODELS[kind].objects.get(pk=body(response)["id"])
        assert getattr(row, field) == Decimal(stored)
    after = events(world.a.tenant, f"{kind}.created")[-1].payload["after"]
    assert after[field] == stored


@pytest.mark.parametrize(("kind", "field"), FIELDS)
@pytest.mark.parametrize(
    ("bad", "code"),
    [
        ("2.1255", "max_decimal_places"),
        ("0.0001", "max_decimal_places"),
        ("1.0000", "max_decimal_places"),
        ("100000000000", "max_whole_digits"),
        (100_000_000_000, "max_whole_digits"),
        ("999999999999.999", "max_digits"),
        (2.5, "float_not_allowed"),
        (3.0, "float_not_allowed"),
        (True, "float_not_allowed"),
        ("2,5", "invalid"),
        ("1e2", "invalid"),
        ("+1", "invalid"),
        (" 1", "invalid"),
        ("1.", "invalid"),
        (".5", "invalid"),
        ("", "invalid"),
        ("NaN", "invalid"),
        ("Infinity", "invalid"),
        ("\u0665", "invalid"),
        ("-0", "negative_zero"),
        ("-0.000", "negative_zero"),
        (None, "null"),
        ([1], "invalid"),
    ],
)
def test_an_inexact_or_ambiguous_quantity_is_refused(
    world: World, kind: str, field: str, bad: Any, code: str
) -> None:
    before = event_count(world.a.tenant)
    response = send(world, kind, field, bad)
    assert errors_of(response)[field][0]["code"] == code
    assert event_count(world.a.tenant) == before


@pytest.mark.parametrize(("kind", "field"), FIELDS)
def test_zero_and_negative_follow_the_rule_of_each_field(
    world: World, kind: str, field: str
) -> None:
    zero, negative = send(world, kind, field, "0.000"), send(world, kind, field, "-0.001")
    if field == "delta":
        assert errors_of(zero)[field][0]["code"] == "zero_delta"
        assert negative.status_code == 201 and body(negative)[field] == "-0.001"
        return
    assert errors_of(negative)[field][0]["code"] == "min_value"
    if field == "on_hand":
        assert zero.status_code == 201 and body(zero)[field] == "0.000"
    else:
        assert errors_of(zero)[field][0]["code"] == "min_value"


def test_an_adjustment_below_the_range_is_refused(world: World) -> None:
    response = send(world, "stockadjustment", "delta", "-100000000000")
    assert errors_of(response)["delta"][0]["code"] == "max_whole_digits"


def test_patch_audits_the_exact_change_and_ignores_a_change_of_scale(world: World) -> None:
    row = create("sale", world.a, quantity="2.5")
    c = client(world.a)
    before = event_count(world.a.tenant)
    same = c.patch(url("sale", row["id"]), {"quantity": "2.500"}, format="json")
    assert same.status_code == 200 and event_count(world.a.tenant) == before
    c.patch(url("sale", row["id"]), {"quantity": "2.501"}, format="json")
    changes = events(world.a.tenant, "sale.updated")[-1].payload["changes"]
    assert changes == {"quantity": {"old": "2.500", "new": "2.501"}}
    other = c.patch(url("sale", row["id"]), {"unit_price": "1"}, format="json")
    assert body(other)["quantity"] == "2.501"  # untouched by a PATCH of another field
    refused = c.patch(url("sale", row["id"]), {"quantity": "2.5011"}, format="json")
    assert errors_of(refused)["quantity"][0]["code"] == "max_decimal_places"


def test_quantities_sort_as_numbers(world: World) -> None:
    for quantity in ("10", "9.5", "9.25", "0.001"):
        create("sale", world.a, quantity=quantity)
    rows = body(client(world.a).get(url("sale") + "?ordering=quantity"))["results"]
    values = [Decimal(row["quantity"]) for row in rows]
    assert values == sorted(values) and len(values) >= 4


# ---- write paths that skip full_clean() ---------------------------------------------------------


@pytest.fixture
def item(world: World) -> Iterator[Item]:
    with tenant_context(world.a.tenant):
        yield Item.objects.create(sku="D", name="d", stock_unit="kg")


def sale(item: Item, quantity: Any) -> Sale:
    from history.services import get_default_location

    return Sale(date="2026-01-01", item=item, location=get_default_location(), quantity=quantity)


BAD_VALUES = [Decimal("2.1255"), 2.5, True, Decimal("NaN"), Decimal("Infinity"), Decimal("1e11")]


@pytest.mark.parametrize("bad", BAD_VALUES)
def test_no_orm_write_path_rounds_or_accepts_an_inexact_value(item: Item, bad: Any) -> None:
    with pytest.raises(ValidationError):
        sale(item, bad).full_clean()
    with pytest.raises(ValidationError), transaction.atomic():
        sale(item, bad).save()
    with pytest.raises(ValidationError), transaction.atomic():
        Sale.objects.bulk_create([sale(item, bad)])
    stored = sale(item, Decimal("1.5"))
    stored.save()
    with pytest.raises(ValidationError), transaction.atomic():
        Sale.objects.filter(pk=stored.pk).update(quantity=bad)
    stored.refresh_from_db()
    assert stored.quantity == Decimal("1.5")
    assert Sale.objects.filter(item=item).count() == 1


@pytest.mark.parametrize(
    "expression",
    [
        F("quantity") * Decimal("1.5"),
        F("quantity"),
        Value(Decimal("2.1255")),
        Value(Decimal("2.5")),
        Cast(Value(Decimal("2.5"), output_field=QuantityField()), IntegerField()),
    ],
)
def test_a_database_expression_is_refused_on_every_write_path(item: Item, expression: Any) -> None:
    stored = sale(item, Decimal("1.001"))
    stored.save()
    with pytest.raises(TypeError, match="database expression"), transaction.atomic():
        Sale.objects.filter(pk=stored.pk).update(quantity=expression)
    stored.quantity = expression
    with pytest.raises(TypeError, match="database expression"), transaction.atomic():
        stored.save()
    with pytest.raises(TypeError, match="database expression"), transaction.atomic():
        Sale.objects.bulk_update([stored], ["quantity"])
    if isinstance(expression, Value | Cast):  # F() cannot refer to a column in an INSERT at all
        with pytest.raises(TypeError, match="database expression"), transaction.atomic():
            sale(item, expression).save()
    assert Sale.objects.get(pk=stored.pk).quantity == Decimal("1.001")


def test_bulk_update_writes_plain_values_and_refuses_inexact_ones(item: Item) -> None:
    rows = [sale(item, 1), sale(item, 2)]
    Sale.objects.bulk_create(rows)
    rows[0].quantity, rows[1].quantity = Decimal("2.125"), 3
    assert Sale.objects.bulk_update(rows, ["quantity"]) == 2
    bad: Any
    for bad in BAD_VALUES:
        rows[1].quantity = bad
        with pytest.raises(ValidationError), transaction.atomic():
            Sale.objects.bulk_update(rows, ["quantity"])
    stored = [Sale.objects.get(pk=row.pk).quantity for row in rows]
    assert stored == [Decimal("2.125"), Decimal("3")]


def test_a_part_created_without_moq_is_audited_in_the_stored_form(world: World) -> None:
    """The model default has the stored scale, so later snapshots show no false change."""
    row = body(send(world, "supplierpart", "pack_size", "10"))
    after = events(world.a.tenant, "supplierpart.created")[-1].payload["after"]
    assert (row["moq"], after["moq"]) == ("1.000", "1.000")
    assert (row["pack_size"], after["pack_size"]) == ("10.000", "10.000")


def test_sums_of_many_small_decimals_are_exact(item: Item) -> None:
    Sale.objects.bulk_create([sale(item, Decimal("0.001")) for _ in range(1000)])
    Sale.objects.bulk_create([sale(item, Decimal("0.1")), sale(item, Decimal("0.2"))])
    total = Sale.objects.filter(item=item).aggregate(total=Sum("quantity"))["total"]
    if connection.vendor == "postgresql":  # SQLite adds as binary floats
        assert total == Decimal("1.300")
    assert sum(s.quantity for s in Sale.objects.filter(item=item)) == Decimal("1.300")


# ---- database constraints, by raw SQL ------------------------------------------------------------


@POSTGRES
@pytest.mark.parametrize(
    ("kind", "field", "refused"),
    [
        ("sale", "quantity", ["0", "-0.001", "'NaN'", "0.0004", "100000000000"]),
        ("purchase", "quantity", ["0", "-0.001", "'NaN'", "0.0004", "100000000000"]),
        ("supplierpart", "moq", ["0", "-0.001", "'NaN'", "0.0004", "100000000000"]),
        ("supplierpart", "pack_size", ["0", "-0.001", "'NaN'", "0.0004", "100000000000"]),
        ("stockrecord", "on_hand", ["-0.001", "'NaN'", "'Infinity'", "100000000000"]),
        ("stockadjustment", "delta", ["0", "'NaN'", "'-Infinity'", "-100000000000"]),
    ],
)
def test_the_database_refuses_bad_quantities(
    world: World, kind: str, field: str, refused: list[str]
) -> None:
    pk = body(send(world, kind, field, "2.5"))["id"]
    table = MODELS[kind]._meta.db_table
    for literal in [*refused, "NULL"]:
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET {field} = {literal} WHERE id = %s", [pk])  # noqa: S608
    with connection.cursor() as cursor:
        cursor.execute(f"UPDATE {table} SET {field} = 0.001 WHERE id = %s", [pk])  # noqa: S608
        assert cursor.rowcount == 1


# ---- migration -----------------------------------------------------------------------------------


@POSTGRES
def test_the_migration_keeps_integers_and_refuses_a_lossy_reverse(
    transactional_audit_db: None,
) -> None:
    from django.db.migrations.executor import MigrationExecutor

    def migrate(*targets: tuple[str, str]) -> None:
        MigrationExecutor(connection).migrate(list(targets))

    old = (("history", "0001_initial"), ("catalog", "0004_units_net_content_pack_unit"))
    # The latest migrations: the models used below need every later column (S2-22 deleted_at).
    graph = MigrationExecutor(connection).loader.graph
    new = (*graph.leaf_nodes("catalog"), *graph.leaf_nodes("history"))
    tenant = Tenant.objects.create(name="Mig", slug="mig")
    with tenant_context(tenant):
        item = Item.objects.create(sku="M", name="m", stock_unit="kg")
        supplier = Supplier.objects.create(name="S")
        part = SupplierPart.objects.create(
            supplier=supplier, item=item, moq=20, pack_size=10, pack_unit="box",
            lead_time_days=1, unit_cost="1",
        )  # fmt: skip
        row = sale(item, 2_147_483_647)
        row.save()

    def refused(match: str) -> None:
        with pytest.raises(RuntimeError, match=match):
            migrate(*old)
        migrate(*new)  # later migrations were reversed before the refusal

    try:
        with tenant_context(tenant):
            Sale.objects.filter(pk=row.pk).update(quantity=Decimal("2.5"))
        refused(r"history\.Sale\.quantity: 1 row")
        with tenant_context(tenant):
            assert Sale.objects.get(pk=row.pk).quantity == Decimal("2.5")
            Sale.objects.filter(pk=row.pk).update(quantity=2_147_483_648)
        refused(r"history\.Sale\.quantity: 1 row")
        with tenant_context(tenant):
            Sale.objects.filter(pk=row.pk).update(quantity=2_147_483_647)

        migrate(*old)
        with connection.cursor() as cursor:
            cursor.execute("SELECT quantity FROM history_sale WHERE id = %s", [row.pk])
            assert cursor.fetchone() == (2_147_483_647,)
        migrate(*new)
        with tenant_context(tenant):
            assert Sale.objects.get(pk=row.pk).quantity == Decimal("2147483647.000")
            part.refresh_from_db()
            assert (part.moq, part.pack_size) == (Decimal("20.000"), Decimal("10.000"))
            SupplierPart.objects.filter(pk=part.pk).update(moq=Decimal("0.5"))
        refused(r"catalog\.SupplierPart\.moq: 1 row")
    finally:
        migrate(*new)


@POSTGRES
def test_the_reverse_guard_locks_every_table_before_it_counts(world: World) -> None:
    from catalog.migrations._lossless_reverse import refuse_lossy_reverse
    from django.apps import apps

    fields = {
        "Sale": ("quantity",),
        "Purchase": ("quantity",),
        "StockRecord": ("on_hand",),
        "StockAdjustment": ("delta",),
    }

    class Editor:
        pass

    editor: Any = Editor()
    editor.connection = connection
    with tenant_context(world.a.tenant):  # the live models are tenant-scoped, migration ones not
        refuse_lossy_reverse("history", fields)(apps, editor)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relation::regclass::text FROM pg_locks "
            "WHERE pid = pg_backend_pid() AND mode = 'AccessExclusiveLock' AND granted"
        )
        locked = {name for (name,) in cursor.fetchall()}
    assert {apps.get_model("history", name)._meta.db_table for name in fields} <= locked


def test_the_reverse_guard_is_the_last_operation_of_both_migrations() -> None:
    """Django reverses operations last to first, so the guard must be last to run first."""
    from django.db.migrations.operations import RunPython

    for name in (
        "catalog.migrations.0005_decimal_quantities",
        "history.migrations.0002_decimal_quantities",
    ):
        operations = importlib.import_module(name).Migration.operations
        assert isinstance(operations[-1], RunPython) and operations[-1].reversible
