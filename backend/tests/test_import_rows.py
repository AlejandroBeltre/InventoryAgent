"""S2-05 (FR-B3, AC-4): what a file's rows become. Good, bad and mixed files, CSV and XLSX.

The rule under test everywhere: a row is imported exactly as written or rejected with its row
number, column and reason. Nothing is corrected silently.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest
from catalog.models import Item, Supplier, SupplierPart
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from history.models import Purchase, Sale, StockRecord
from history.services import get_default_location, validate_new_records, validate_record
from imports.models import ImportRowError
from tenants.context import tenant_context

from tests.harness.world import World
from tests.import_helpers import (
    ENTITIES,
    HEADERS,
    MODELS,
    audit_events,
    body,
    checked,
    client,
    committed,
    count,
    csv_bytes,
    errors,
    file_bytes,
    good,
    route,
    seed_catalog,
    xlsx_bytes,
)

FORMATS = ["csv", "xlsx"]


def check_rows(world: World, entity: str, *rows: list[Any], fmt: str = "csv") -> Any:
    content = file_bytes([HEADERS[entity], *rows], fmt)
    return checked(client(world.a), entity, content, f"file.{fmt}")


def reasons(world: World, entity: str, *rows: list[Any], fmt: str = "csv") -> Any:
    job = check_rows(world, entity, *rows, fmt=fmt)
    assert job["status"] == "ready", job["error"]
    return errors(world.a.tenant, job["id"])


# ---- good, bad and mixed files of every entity --------------------------------------------------


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("entity", ENTITIES)
def test_a_good_file_imports_every_row(world: World, entity: str, fmt: str) -> None:
    seed_catalog(world.a.tenant)
    before = count(world.a.tenant, entity)
    job = check_rows(world, entity, good(entity), fmt=fmt)
    assert (job["status"], job["total_rows"], job["valid_rows"], job["invalid_rows"]) == (
        "ready",
        1,
        1,
        0,
    )
    assert job["can_commit"] and job["preview"][0]["row"] == 2
    assert count(world.a.tenant, entity) == before  # the check writes nothing
    done = committed(client(world.a), job["id"])
    assert (done["status"], done["imported_rows"]) == ("succeeded", 1)
    assert count(world.a.tenant, entity) == before + 1


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("entity", ENTITIES)
def test_a_bad_file_rejects_every_row_with_row_column_and_reason(
    world: World, entity: str, fmt: str
) -> None:
    seed_catalog(world.a.tenant)
    before = count(world.a.tenant, entity)
    required = {
        "items": ["sku", "name", "stock_unit"],
        "suppliers": ["name"],
        "supplier_parts": [
            "supplier",
            "sku",
            "moq",
            "pack_size",
            "pack_unit",
            "lead_time_days",
            "unit_cost",
        ],
        "sales": ["date", "sku", "quantity"],
        "purchases": ["ordered_date", "supplier", "sku", "quantity", "unit_cost"],
        "stock": ["as_of_date", "sku", "on_hand"],
    }[entity]
    optional = next(key for key in HEADERS[entity] if key not in required)
    row = ["?" if key == optional else "" for key in HEADERS[entity]]
    job = check_rows(world, entity, row, fmt=fmt)
    assert (job["status"], job["valid_rows"], job["invalid_rows"]) == ("ready", 0, 1)
    found = errors(world.a.tenant, job["id"])
    assert [(2, key, "required") for key in required] == [e for e in found if e[2] == "required"]
    assert {e[1] for e in found if e[2] != "required"} >= {optional}
    assert not job["can_commit"]
    refused = client(world.a).post(route("import-commit", job["id"]))
    assert (refused.status_code, body(refused)["code"]) == (409, "no_valid_rows")
    assert count(world.a.tenant, entity) == before


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("entity", ENTITIES)
def test_a_mixed_file_imports_the_valid_rows_only(world: World, entity: str, fmt: str) -> None:
    seed_catalog(world.a.tenant)
    before = count(world.a.tenant, entity)
    bad = good(entity)
    bad[0] = " padded"
    blank = [""] * len(bad)
    job = check_rows(world, entity, bad, blank, good(entity), fmt=fmt)
    assert (job["total_rows"], job["valid_rows"], job["invalid_rows"], job["blank_rows"]) == (
        2,
        1,
        1,
        1,
    )
    assert job["preview"][0]["row"] == 4  # as the spreadsheet numbers it
    assert {e[0] for e in errors(world.a.tenant, job["id"])} == {2}
    done = committed(client(world.a), job["id"])
    assert (done["status"], done["imported_rows"]) == ("completed_with_rejections", 1)
    assert count(world.a.tenant, entity) == before + 1


# ---- the stored values are the file's -----------------------------------------------------------


def test_the_stored_and_audited_values_are_exact(world: World) -> None:
    seed_catalog(world.a.tenant)
    job = check_rows(world, "sales", good("sales", unit_price="0.1"))
    assert job["preview"][0]["values"]["quantity"] == "2.500"
    committed(client(world.a), job["id"])
    with tenant_context(world.a.tenant):
        sale = Sale.objects.latest("id")
        assert (sale.quantity, sale.unit_price) == (Decimal("2.500"), Decimal("0.1000"))
        assert sale.date == date(2026, 1, 2) and sale.location == get_default_location()
        assert sale.item.sku == "I-1"
        rows = audit_events(world.a.tenant, "import.rows_created")[0].payload["rows"]
        assert rows[0]["quantity"] == "2.500" and rows[0]["id"] == sale.pk


def test_a_blank_optional_cell_takes_the_documented_default(world: World) -> None:
    seed_catalog(world.a.tenant)
    for entity in ("items", "stock"):
        committed(client(world.a), check_rows(world, entity, good(entity))["id"])
    with tenant_context(world.a.tenant):
        assert Item.objects.get(sku="NEW-1").is_active
        record = StockRecord.objects.latest("id")
        assert record.source == "count" and record.on_hand == Decimal("2.5")


def test_a_purchase_links_the_supplier_part_of_its_pair(world: World) -> None:
    seed_catalog(world.a.tenant)
    committed(client(world.a), check_rows(world, "supplier_parts", good("supplier_parts"))["id"])
    job = check_rows(world, "purchases", good("purchases"))
    assert job["preview"][0]["values"]["has_supplier_part"] is True
    committed(client(world.a), job["id"])
    with tenant_context(world.a.tenant):
        assert Purchase.objects.latest("id").supplier_part == SupplierPart.objects.get()


# ---- one bad cell -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity", "column", "value", "code"),
    [
        ("sales", "quantity", "12,5", "decimal_format"),
        ("sales", "quantity", "1,000", "decimal_format"),
        ("sales", "quantity", "1e2", "decimal_format"),
        ("sales", "quantity", " 5", "decimal_format"),
        ("sales", "quantity", "NaN", "decimal_format"),
        ("sales", "quantity", "Infinity", "decimal_format"),
        ("sales", "quantity", "٣", "decimal_format"),
        ("sales", "quantity", "1.2345", "max_decimals"),
        ("sales", "quantity", "1" * 13, "max_quantity"),
        ("sales", "quantity", "-1", "positive_number"),
        ("sales", "quantity", "0", "positive_number"),
        ("sales", "unit_price", "-0.01", "negative"),
        ("sales", "unit_price", "1.00001", "max_decimals"),
        ("sales", "date", "02/01/2026", "invalid_date"),
        ("sales", "date", "2026-02-30", "invalid_date"),
        ("sales", "date", "2026-1-2", "invalid_date"),
        ("sales", "date", "2026-01-02 10:00", "invalid_date"),
        ("sales", "date", "1899-12-31", "date_out_of_range"),
        ("sales", "date", "9999-12-31", "date_out_of_range"),
        ("sales", "sku", "NOPE", "unknown_item"),
        ("sales", "sku", "i-1", "unknown_item"),
        ("sales", "sku", "I-1 ", "whitespace"),
        ("purchases", "supplier", "Nobody", "unknown_supplier"),
        ("purchases", "received_date", "2026-01-01", "received_before_ordered"),
        ("supplier_parts", "lead_time_days", "7.5", "not_integer"),
        ("supplier_parts", "lead_time_days", "-1", "negative"),
        ("supplier_parts", "lead_time_days", "9" * 12, "max_quantity"),
        ("supplier_parts", "pack_unit", "kilo", "invalid_unit"),
        ("supplier_parts", "moq", "0", "positive_number"),
        ("supplier_parts", "is_active", "1", "invalid_boolean"),
        ("items", "stock_unit", "KG", "invalid_unit"),
        ("items", "sku", "A\u200bB", "invisible_characters"),
        ("items", "sku", "A\u00adB", "invisible_characters"),
        ("items", "name", "A\u3164B", "invisible_characters"),
        ("items", "sku", "AB\ufe0f", "invisible_characters"),
        ("items", "name", "A\u202eB", "control_characters"),
        ("items", "name", "A\nB", "control_characters"),
        ("items", "name", "x" * 201, "too_long"),
        ("stock", "source", "guess", "invalid_choice"),
        ("stock", "on_hand", "-1", "negative"),
    ],
)
def test_a_bad_cell_is_rejected_with_its_reason(
    world: World, entity: str, column: str, value: str, code: str
) -> None:
    seed_catalog(world.a.tenant)
    assert reasons(world, entity, good(entity, **{column: value})) == [(2, column, code)]


@pytest.mark.parametrize(
    ("entity", "column", "ahead"),
    [
        ("sales", "date", 1),
        ("stock", "as_of_date", 1),
        ("purchases", "received_date", 1),
        ("purchases", "ordered_date", 365),
    ],
)
def test_the_last_date_of_each_file_is_the_last_date_of_its_form(
    world: World, entity: str, column: str, ahead: int
) -> None:
    """What already happened: tomorrow at the latest (S2-38)."""
    seed_catalog(world.a.tenant)
    blank = {"received_date": ""} if column == "ordered_date" else {}
    last, after = (
        (timezone.localdate() + timedelta(days=days)).isoformat() for days in (ahead, ahead + 1)
    )
    rows = [good(entity, **{**blank, column: value}) for value in (last, after)]
    job = check_rows(world, entity, *rows)
    assert job["valid_rows"] == 1
    assert errors(world.a.tenant, job["id"]) == [(3, column, "date_out_of_range")]
    with tenant_context(world.a.tenant):
        assert ImportRowError.objects.get(job_id=job["id"]).params["max"] == last


def test_every_reason_of_a_row_is_reported(world: World) -> None:
    seed_catalog(world.a.tenant)
    found = reasons(world, "sales", good("sales", date="x", sku="NOPE", quantity="y"))
    assert found == [
        (2, "date", "invalid_date"),
        (2, "sku", "unknown_item"),
        (2, "quantity", "decimal_format"),
    ]


@pytest.mark.parametrize(
    ("given", "missing"),
    [("net_content_quantity", "net_content_unit"), ("net_content_unit", "net_content_quantity")],
)
def test_net_content_needs_both_parts(world: World, given: str, missing: str) -> None:
    value = "5" if given == "net_content_quantity" else "kg"
    row = good("items", stock_unit="bag", **{given: value})
    assert reasons(world, "items", row) == [(2, missing, "net_content_both")]


def test_a_count_above_zero_marked_out_of_stock_is_rejected(world: World) -> None:
    """S2-39. The contradiction is refused, not resolved for the user."""
    seed_catalog(world.a.tenant)
    rows = [
        good("stock", as_of_date=f"2026-01-0{day}", on_hand=on_hand, is_stockout=flag)
        for day, on_hand, flag in ((1, "5", "yes"), (2, "0", "yes"), (3, "5", "no"), (4, "0", ""))
    ]
    job = check_rows(world, "stock", *rows)
    assert job["valid_rows"] == 3
    assert errors(world.a.tenant, job["id"]) == [(2, "is_stockout", "stockout_with_stock")]


@pytest.mark.parametrize("word", ["yes", "Sí", "si", "TRUE", "verdadero"])
def test_yes_words(world: World, word: str) -> None:
    job = check_rows(world, "suppliers", good("suppliers", is_active=word))
    assert job["preview"][0]["values"]["is_active"] is True


@pytest.mark.parametrize("word", ["no", "False", "FALSO"])
def test_no_words(world: World, word: str) -> None:
    job = check_rows(world, "suppliers", good("suppliers", is_active=word))
    assert job["preview"][0]["values"]["is_active"] is False


def test_a_ragged_row_is_rejected_not_padded(world: World) -> None:
    seed_catalog(world.a.tenant)
    content = b"date,sku,quantity\n2026-01-02,I-1,12,5\n2026-01-02,I-1\n2026-01-02,I-1,3\n"
    job = checked(client(world.a), "sales", content)
    assert errors(world.a.tenant, job["id"]) == [
        (2, "", "wrong_column_count"),
        (3, "", "wrong_column_count"),
    ]
    assert job["valid_rows"] == 1


# ---- keys ---------------------------------------------------------------------------------------


def test_every_row_of_a_repeated_key_is_rejected(world: World) -> None:
    seed_catalog(world.a.tenant)
    rows = [good("items"), good("items", sku="OK"), good("items"), good("items")]
    job = check_rows(world, "items", *rows)
    assert errors(world.a.tenant, job["id"]) == [
        (row, "sku", "duplicate_in_file") for row in (2, 4, 5)
    ]
    assert job["valid_rows"] == 1


def test_an_existing_key_is_rejected_never_updated(world: World) -> None:
    item, _ = seed_catalog(world.a.tenant)
    assert reasons(world, "items", good("items", sku="I-1", name="Changed")) == [
        (2, "sku", "already_exists")
    ]
    with tenant_context(world.a.tenant):
        item.refresh_from_db()
    assert item.name == "Item one"
    for entity, column in (("supplier_parts", "sku"), ("stock", "as_of_date")):
        committed(client(world.a), check_rows(world, entity, good(entity))["id"])
        assert reasons(world, entity, good(entity)) == [(2, column, "already_exists")]


def test_a_key_that_differs_only_in_case_is_a_warning(world: World) -> None:
    seed_catalog(world.a.tenant)
    job = check_rows(world, "items", good("items", sku="i-1"))
    assert job["valid_rows"] == 1
    assert [(w["code"], w["params"]) for w in job["warnings"]] == [
        ("similar_key", {"count": 1, "rows": [2]})
    ]


def test_another_tenants_records_are_unknown_and_do_not_clash(world: World) -> None:
    seed_catalog(world.b.tenant)
    assert reasons(world, "sales", good("sales")) == [(2, "sku", "unknown_item")]
    assert reasons(world, "items", good("items", sku="I-1")) == []


# ---- inactive references (owner's rule, S2-21) ---------------------------------------------------


@pytest.mark.parametrize("entity", ["purchases", "supplier_parts"])
@pytest.mark.parametrize(
    ("which", "expected"),
    [("item", ("sku", "item_inactive")), ("supplier", ("supplier", "supplier_inactive"))],
)
def test_new_rows_on_an_inactive_item_or_supplier_are_rejected(
    world: World, entity: str, which: str, expected: tuple[str, str]
) -> None:
    item, supplier = seed_catalog(world.a.tenant)
    with tenant_context(world.a.tenant):
        model, pk = (Item, item.pk) if which == "item" else (Supplier, supplier.pk)
        model.objects.filter(pk=pk).update(is_active=False)
    assert reasons(world, entity, good(entity)) == [(2, *expected)]
    if which == "item":  # history of an item that is no longer sold still imports, as in the API
        assert reasons(world, "sales", good("sales")) == []
        assert reasons(world, "stock", good("stock")) == []


def test_a_purchase_on_an_inactive_supplier_part_is_rejected(world: World) -> None:
    seed_catalog(world.a.tenant)
    part = good("supplier_parts", is_active="no")
    committed(client(world.a), check_rows(world, "supplier_parts", part)["id"])
    assert reasons(world, "purchases", good("purchases")) == [(2, "sku", "supplier_part_inactive")]


# ---- Excel cells --------------------------------------------------------------------------------


def excel(world: World, entity: str, row: list[Any]) -> Any:
    return checked(client(world.a), entity, xlsx_bytes([HEADERS[entity], row]), "book.xlsx")


def test_excel_numbers_and_dates_are_read_as_excel_shows_them(world: World) -> None:
    with tenant_context(world.a.tenant):
        Item.objects.create(sku="1001", name="n", stock_unit="kg")
    job = excel(world, "sales", [datetime(2026, 1, 2), 1001, 2.5, 0.1])
    assert errors(world.a.tenant, job["id"]) == []
    values = job["preview"][0]["values"]
    assert (values["date"], values["sku"], values["quantity"], values["unit_price"]) == (
        "2026-01-02",
        "1001",
        "2.500",
        "0.1000",
    )


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ([datetime(2026, 1, 2, 10, 30), "I-1", 1, ""], ("date", "invalid_date")),
        ([46024, "I-1", 1, ""], ("date", "invalid_date")),
        (["2026-01-02", True, 1, ""], ("sku", "not_text")),
        (["2026-01-02", 10.5, 1, ""], ("sku", "not_text")),
        (["2026-01-02", datetime(2026, 1, 2), 1, ""], ("sku", "not_text")),
        (["2026-01-02", "I-1", "=1+1", ""], ("quantity", "formula")),
        (["2026-01-02", "I-1", "#DIV/0!", ""], ("quantity", "excel_error")),
        (["2026-01-02", "I-1", True, ""], ("quantity", "decimal_format")),
        (["2026-01-02", "I-1", 1.23456, ""], ("quantity", "max_decimals")),
    ],
)
def test_excel_cells_that_cannot_be_taken_as_written(
    world: World, row: list[Any], expected: tuple[str, str]
) -> None:
    seed_catalog(world.a.tenant)
    job = excel(world, "sales", row)
    assert errors(world.a.tenant, job["id"]) == [(2, *expected)]


@pytest.mark.parametrize(
    ("number", "code"), [(1e30, "max_quantity"), (1e300, "max_quantity"), (7.5, "not_integer")]
)
def test_a_huge_or_broken_excel_integer_rejects_its_row(
    world: World, number: float, code: str
) -> None:
    seed_catalog(world.a.tenant)
    row: list[Any] = good("supplier_parts")
    row[HEADERS["supplier_parts"].index("lead_time_days")] = number
    job = excel(world, "supplier_parts", row)
    assert errors(world.a.tenant, job["id"]) == [(2, "lead_time_days", code)]


def test_a_sku_that_excel_formats_as_a_number_is_not_guessed(world: World) -> None:
    """Shown as 00042, stored as 42: neither is certain."""
    import io

    from openpyxl import Workbook

    book = Workbook()
    book.active.append(HEADERS["items"])
    book.active.append([42, "Name", "kg"])
    book.active["A2"].number_format = "00000"
    out = io.BytesIO()
    book.save(out)
    job = checked(client(world.a), "items", out.getvalue(), "book.xlsx")
    assert errors(world.a.tenant, job["id"]) == [(2, "sku", "not_text")]


# ---- the bulk validation equals the single one ---------------------------------------------------


@pytest.mark.parametrize("entity", ENTITIES)
def test_bulk_validation_accepts_and_refuses_what_validate_record_does(
    world: World, entity: str
) -> None:
    """`validate_new_records` replaces `validate_record` for a bulk load (minutes to seconds)."""
    item, supplier = seed_catalog(world.a.tenant)
    changes: dict[str, list[dict[str, Any]]] = {
        "items": [{}, {"sku": ""}, {"name": "x" * 201}, {"stock_unit": "zz"}],
        "suppliers": [{}, {"name": ""}],
        "supplier_parts": [{}, {"moq": Decimal(0)}, {"pack_unit": "zz"}, {"unit_cost": "-1"}],
        "sales": [{}, {"quantity": Decimal(-1)}, {"quantity": None}],
        "purchases": [{}, {"received_date": date(2025, 1, 1)}, {"quantity": "1.2345"}],
        "stock": [{}, {"on_hand": Decimal(-1)}, {"source": "zz"}],
    }
    with tenant_context(world.a.tenant):
        location = get_default_location()
        refs: dict[str, Any] = {"item": item, "supplier": supplier, "location": location}
        base: dict[str, dict[str, Any]] = {
            "items": {"sku": "N", "name": "n", "stock_unit": "kg"},
            "suppliers": {"name": "N"},
            "supplier_parts": {
                "item": item,
                "supplier": supplier,
                "pack_unit": "box",
                "lead_time_days": 1,
                "unit_cost": Decimal(1),
            },
            "sales": {
                "item": item,
                "location": location,
                "date": date(2026, 1, 1),
                "quantity": Decimal(1),
            },
            "purchases": {
                **refs,
                "ordered_date": date(2026, 1, 1),
                "quantity": Decimal(1),
                "unit_cost": Decimal(1),
            },
            "stock": {
                "item": item,
                "location": location,
                "as_of_date": date(2026, 1, 1),
                "on_hand": Decimal(1),
            },
        }
        verdicts = []
        for change in changes[entity]:
            outcome = []
            for check in (validate_record, lambda obj: validate_new_records([obj])):
                try:
                    with transaction.atomic():
                        obj = MODELS[entity](**{**base[entity], **change})
                        check(obj)
                        # What only the database checks is part of the bulk path.
                        MODELS[entity].objects.bulk_create([obj])
                        transaction.set_rollback(True)
                    outcome.append(True)
                except (ValidationError, IntegrityError):
                    outcome.append(False)
            assert outcome[0] == outcome[1], change
            verdicts.append(outcome[0])
    assert verdicts == [True] + [False] * (len(verdicts) - 1)


def test_bulk_validation_is_for_new_rows_in_a_transaction(world: World) -> None:
    with tenant_context(world.a.tenant), pytest.raises(ValueError, match="new rows"):
        validate_new_records([cast(Item, world.a.item)])


def test_semicolon_and_tab_files_and_spanish_headers(world: World) -> None:
    seed_catalog(world.a.tenant)
    for delimiter in (";", "\t"):
        content = csv_bytes([["Fecha", "SKU", "Cantidad"], ["2026-01-02", "I-1", "2"]], delimiter)
        job = checked(client(world.a), "sales", b"\xef\xbb\xbf" + content)
        assert (job["valid_rows"], job["invalid_rows"]) == (1, 0), job
