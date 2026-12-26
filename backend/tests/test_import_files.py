"""S2-05: files as a whole. Hostile, damaged, wrong or ambiguous files end in `failed`, a reason
and no rows; templates come back as they went out; the error report is safe to open."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import timedelta
from typing import Any

import pytest
from django.utils import translation
from imports import readers
from imports.entities import COLUMNS
from imports.messages import JOB_MESSAGES, ROW_MESSAGES, WARNING_MESSAGES, render
from imports.models import Entity
from imports.report import spreadsheet_safe
from openpyxl import Workbook

from tests.harness.world import World
from tests.import_helpers import (
    ENTITIES,
    GOOD,
    HEADERS,
    checked,
    client,
    count,
    csv_bytes,
    good,
    read_xlsx,
    route,
    seed_catalog,
    xlsx_bytes,
)

SALES = HEADERS["sales"]


def failure(world: World, content: bytes, name: str = "file.csv", entity: str = "sales") -> Any:
    """Upload, require `failed` with no rows and no file left, and return the error."""
    seed_catalog(world.a.tenant)
    before = count(world.a.tenant, entity)
    job = checked(client(world.a), entity, content, name)
    assert job["status"] == "failed" and not job["can_commit"], job
    assert job["finished_at"] and job["error"]["message"]
    assert count(world.a.tenant, entity) == before
    return job["error"]


def rezip(content: bytes, part: str, change: Any) -> bytes:
    """The same workbook with one part rewritten."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(out, "w", 8) as new:
        for entry in old.infolist():
            data = old.read(entry)
            new.writestr(entry.filename, change(data) if entry.filename == part else data)
    return out.getvalue()


SHEET = "xl/worksheets/sheet1.xml"
BOOK = xlsx_bytes([SALES, good("sales")])


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("date,sku,quantity\n2026-01-02,ñ,1\n".encode("latin-1"), "invalid_encoding"),
        ("date,sku,quantity\n".encode("utf-16"), "invalid_encoding"),
        (b"date,sku,quantity\n2026-01-02,I\0,1\n", "unreadable"),
        (b'date,sku,quantity\n2026-01-02,"I-1,1\n', "unreadable"),
        (b"date,sku,quantity\n", "empty_file"),
        (b"date,sku,quantity\n,,\n\n", "empty_file"),
        (b"\ndate,sku,quantity\n2026-01-02,I-1,1\n", "missing_header"),
    ],
)
def test_a_csv_that_cannot_be_used(world: World, content: bytes, code: str) -> None:
    assert failure(world, content)["code"] == code


@pytest.mark.parametrize(
    ("header", "code", "names"),
    [
        (["date", "sku"], "missing_columns", ["quantity"]),
        ([*SALES, "discount"], "unknown_columns", ["discount"]),
        ([*SALES, "Cantidad"], "duplicate_columns", ["quantity"]),
    ],
)
@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_the_columns_must_be_the_templates(
    world: World, header: list[str], code: str, names: list[str], fmt: str
) -> None:
    rows = [header, ["2026-01-02", "I-1", "1", "", "x"][: len(header)]]
    content = csv_bytes(rows) if fmt == "csv" else xlsx_bytes(rows)
    error = failure(world, content, f"file.{fmt}")
    assert (error["code"], error["params"]["columns"]) == (code, names)


def test_a_value_under_no_header_rejects_the_row(world: World) -> None:
    seed_catalog(world.a.tenant)
    job = checked(
        client(world.a), "sales", xlsx_bytes([SALES, [*good("sales"), "stray"]]), "a.xlsx"
    )
    assert (job["valid_rows"], job["invalid_rows"]) == (0, 1)


def test_too_many_rows(world: World, settings: Any) -> None:
    settings.IMPORT_MAX_ROWS = 2
    error = failure(world, csv_bytes([SALES, *[good("sales")] * 3]))
    assert (error["code"], error["params"]) == ("too_many_rows", {"max": 2})


def test_two_filled_sheets_are_not_guessed(world: World) -> None:
    book = Workbook()
    for sheet in (book.active, book.create_sheet("Other")):
        sheet.append(SALES)
        sheet.append(good("sales"))
    out = io.BytesIO()
    book.save(out)
    error = failure(world, out.getvalue(), "a.xlsx")
    assert (error["code"], error["params"]["sheets"]) == ("multiple_sheets", ["Sheet", "Other"])


# ---- hostile workbooks --------------------------------------------------------------------------


def _doctype(data: bytes) -> bytes:
    entity = b'<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
    return data.replace(b"<worksheet", entity + b"<worksheet", 1)


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"PK\x03\x04 not a zip at all", "unreadable"),
        (BOOK[: len(BOOK) // 2], "unreadable"),
        (rezip(BOOK, SHEET, _doctype), "unreadable"),
        (rezip(BOOK, SHEET, lambda data: data[:-40]), "unreadable"),
        (rezip(BOOK, SHEET, lambda data: data.replace(b'r="A2"', b'r="A9"')), "unreadable"),
        (rezip(BOOK, SHEET, lambda data: data.replace(b'r="B2"', b'r="A2"')), "unreadable"),
    ],
)
def test_a_damaged_or_hostile_workbook(world: World, content: bytes, code: str) -> None:
    assert failure(world, content, "a.xlsx")["code"] == code


def test_a_zip_bomb_is_refused_before_it_is_unpacked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readers, "MAX_UNCOMPRESSED_BYTES", 1_000_000)
    bomb = rezip(BOOK, "xl/styles.xml", lambda data: b" " * 1_000_001)
    assert len(bomb) < 20_000
    assert failure(world, bomb, "a.xlsx")["code"] == "too_complex"


def test_too_many_zip_entries(world: World) -> None:
    out = io.BytesIO(BOOK)
    with zipfile.ZipFile(out, "a") as archive:
        for number in range(readers.MAX_ZIP_ENTRIES):
            archive.writestr(f"x{number}", "")
    assert failure(world, out.getvalue(), "a.xlsx")["code"] == "too_complex"


def test_a_row_with_too_many_cells(world: World) -> None:
    def widen(data: bytes) -> bytes:
        return data.replace(b"</row>", b"<c/>" * readers.MAX_ROW_NODES + b"</row>", 1)

    assert failure(world, rezip(BOOK, SHEET, widen), "a.xlsx")["code"] == "too_complex"


def test_too_many_elements_in_the_workbook(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readers, "MAX_NODES", 50)
    assert failure(world, BOOK, "a.xlsx")["code"] == "too_complex"


def test_a_cell_in_the_last_column_does_not_blow_up_the_rows(world: World) -> None:
    """openpyxl alone would pad every row to 16,384 cells."""
    seed_catalog(world.a.tenant)

    def far(data: bytes) -> bytes:
        return data.replace(b"</row>", b'<c r="XFD1" t="inlineStr"><is><t></t></is></c></row>', 1)

    job = checked(client(world.a), "sales", rezip(BOOK, SHEET, far), "a.xlsx")
    assert (job["status"], job["valid_rows"]) == ("ready", 1)


# ---- templates ----------------------------------------------------------------------------------


@pytest.mark.parametrize("language", ["en", "es"])
@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
@pytest.mark.parametrize("entity", ENTITIES)
def test_a_filled_template_imports(world: World, entity: str, fmt: str, language: str) -> None:
    seed_catalog(world.a.tenant)
    api = client(world.a)
    path = route("import-list") + f"templates/{entity}/?type={fmt}&language={language}"
    template = api.get(path)
    assert template.status_code == 200
    assert f"{entity}-{language}.{fmt}" in template["Content-Disposition"]
    empty = checked(api, entity, template.content, f"t.{fmt}")
    assert empty["error"]["code"] == "empty_file"
    row = list(GOOD[entity].values())
    if fmt == "csv":
        content = template.content + csv_bytes([row])
    else:
        book = read_xlsx(template.content)
        for index, value in enumerate(row, start=1):
            book.worksheets[0].cell(2, index).value = value or None
        out = io.BytesIO()
        book.save(out)
        content = out.getvalue()
    job = checked(api, entity, content, f"t.{fmt}")
    assert (job["status"], job["valid_rows"], job["invalid_rows"]) == ("ready", 1, 0), job


def test_the_templates_are_in_both_languages() -> None:
    for columns in COLUMNS.values():
        for column in columns:
            with translation.override("en"):
                english = (column.label(), column.hint())
            with translation.override("es"):
                spanish = (column.label(), column.hint())
            assert all(english) and all(spanish)
            assert english[1] != spanish[1], column.key


def test_no_two_columns_of_a_template_share_a_header() -> None:
    for columns in COLUMNS.values():
        for language in ("en", "es"):
            with translation.override(language):
                labels = [column.label().casefold() for column in columns]
            assert len(set(labels)) == len(labels)


# ---- texts and the report -----------------------------------------------------------------------


def test_every_message_renders_in_both_languages() -> None:
    params: dict[str, Any] = {
        name: 1 for name in ("max", "min", "other", "count", "import_id", "allowed")
    } | {"rows": [1, 2], "columns": ["a"], "sheets": ["a"]}
    for table in (ROW_MESSAGES, JOB_MESSAGES, WARNING_MESSAGES):
        for code in table:
            texts = []
            for language in ("en", "es"):
                with translation.override(language):
                    texts.append(render(table, code, params))
            assert "%(" not in "".join(texts) and texts[0] != texts[1], code


def test_the_error_report_is_localised_and_safe_to_open(world: World) -> None:
    api = client(world.a)
    content = csv_bytes(
        [SALES, good("sales", sku="=cmd|'/c calc'!A1"), good("sales", quantity="-5", sku="@x")]
    )
    job = checked(api, "sales", content)
    response = api.get(route("import-error-report", job["id"]), HTTP_ACCEPT_LANGUAGE="es")
    assert response["Content-Type"] == "text/csv"
    assert response["X-Content-Type-Options"] == "nosniff"
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0] == ["Fila", "Columna", "Valor", "Motivo"]
    assert rows[1][:3] == ["2", "SKU", "'=cmd|'/c calc'!A1"]
    assert [row[2] for row in rows[2:]] == ["'@x", "-5"]
    assert rows[3][1] == "Cantidad" and rows[3][3]


@pytest.mark.parametrize("text", ["=1", "+1", "-1+1", "@a", " =1", "\t=1"])
def test_formula_starts_are_defused(text: str) -> None:
    assert spreadsheet_safe(text) == "'" + text


def test_control_characters_are_shown_escaped(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", csv_bytes([["name"], ["a\u202eb"], ["x" * 400]]))
    shown = api.get(route("importerror-list") + f"?job={job['id']}").json()["results"]
    assert [e["value"] for e in shown] == ["a\\u202eb", "x" * 300 + "…"]
    assert Entity(job["entity"]) is Entity.SUPPLIERS


def test_a_large_file_is_checked_and_imported_in_reasonable_time(
    world: World, django_assert_max_num_queries: Any
) -> None:
    """Queries do not grow with the rows, only with batches."""
    from django.utils import timezone

    from tests.import_helpers import committed

    seed_catalog(world.a.tenant)
    api = client(world.a)
    started = timezone.now()
    content = csv_bytes([SALES, *[good("sales", quantity=str(n)) for n in range(1, 5001)]])
    with django_assert_max_num_queries(60):
        job = checked(api, "sales", content)
    assert job["valid_rows"] == 5000
    with django_assert_max_num_queries(150):
        assert committed(api, job["id"])["imported_rows"] == 5000
    assert timezone.now() - started < timedelta(seconds=60)
