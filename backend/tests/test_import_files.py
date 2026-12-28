"""S2-05: files as a whole. Hostile, damaged, wrong or ambiguous files end in `failed`, a reason
and no rows; templates come back as they went out; the error report is safe to open."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import timedelta
from typing import Any

import pytest
from django.utils import translation
from imports import readers
from imports.entities import COLUMNS
from imports.evaluate import evaluate
from imports.messages import JOB_MESSAGES, ROW_MESSAGES, WARNING_MESSAGES, render
from imports.models import Entity
from openpyxl import Workbook
from tenants.context import tenant_context

from core.downloads import spreadsheet_safe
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
STRINGS = "xl/sharedStrings.xml"
MAIN = b"http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def as_excel(content: bytes) -> bytes:
    """The workbook with its texts in the shared strings part, as Excel saves it. openpyxl writes
    them into the cells."""
    strings: list[bytes] = []

    def share(data: bytes) -> bytes:
        def link(found: re.Match[bytes]) -> bytes:
            strings.append(found[1])
            return b't="s"><v>%d</v>' % (len(strings) - 1)

        return re.sub(rb't="inlineStr"><is>(.*?)</is>', link, data)

    def declare(data: bytes) -> bytes:
        kind = b"application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"
        part = b'<Override PartName="/%s" ContentType="%s"/>' % (STRINGS.encode(), kind)
        return data.replace(b"</Types>", part + b"</Types>")

    out = io.BytesIO(rezip(rezip(content, SHEET, share), "[Content_Types].xml", declare))
    with zipfile.ZipFile(out, "a") as archive:
        items = b"".join(b"<si>%s</si>" % item for item in strings)
        archive.writestr(STRINGS, b'<sst xmlns="%s">%s</sst>' % (MAIN, items))
    return out.getvalue()


BOOK = as_excel(xlsx_bytes([SALES, good("sales")]))


def test_a_workbook_with_shared_strings_imports(world: World) -> None:
    seed_catalog(world.a.tenant)
    job = checked(client(world.a), "sales", BOOK, "a.xlsx")
    assert (job["status"], job["valid_rows"], job["invalid_rows"]) == ("ready", 1, 0)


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
        return data.replace(b"</row>", b"<c/>" * readers.MAX_ITEM_NODES + b"</row>", 1)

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


def test_a_namespace_cannot_switch_the_limits_off(world: World) -> None:
    """expat with a space as separator refused this file at its root, openpyxl did not."""

    def attack(data: bytes) -> bytes:
        data = data.replace(b"<worksheet ", b'<worksheet xmlns:x="a b" ', 1)
        return data.replace(b"</row>", b"<c/>" * readers.MAX_ITEM_NODES + b"</row>", 1)

    assert failure(world, rezip(BOOK, SHEET, attack), "a.xlsx")["code"] == "too_complex"


def test_a_part_read_as_a_whole_has_the_small_limit_whatever_its_root(world: World) -> None:
    styles = b"<sst>" + b"<xf/>" * readers.MAX_PART_NODES + b"</sst>"
    bomb = rezip(BOOK, "xl/styles.xml", lambda _: styles)
    assert failure(world, bomb, "a.xlsx")["code"] == "too_complex"


def test_the_strings_part_reused_as_styles_is_scanned_again(world: World) -> None:
    strings = b"<sst>" + b"<xf/>" * readers.MAX_PART_NODES + b"</sst>"
    bomb = rezip(BOOK, "xl/styles.xml", lambda _: strings)
    bomb = rezip(
        bomb,
        "[Content_Types].xml",
        lambda data: data.replace(b"/xl/sharedStrings.xml", b"/xl/styles.xml"),
    )
    assert failure(world, bomb, "a.xlsx")["code"] == "too_complex"


@pytest.mark.parametrize(
    "body",
    [
        b"<si>" + b"<r><t/></r>" * readers.MAX_ITEM_NODES + b"</si>",
        b"<si>" + b"<si/>" * readers.MAX_ITEM_NODES + b"</si>",  # nested ones do not reset it
        b"<x>" * (readers.MAX_DEPTH + 1) + b"</x>" * (readers.MAX_DEPTH + 1),
    ],
)
def test_one_huge_string_or_a_deep_tree(world: World, body: bytes) -> None:
    root = b'<sst xmlns="%s">' % MAIN
    assert (
        failure(world, rezip(BOOK, STRINGS, lambda _: root + body + b"</sst>"), "a.xlsx")["code"]
        == "too_complex"
    )


def _sheet_list(count: int, target: str) -> bytes:
    """A workbook that lists `count` more sheets."""

    def names(data: bytes) -> bytes:
        more = "".join(
            f'<sheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
            f' name="s{n}" sheetId="{n + 100}" r:id="x{n}"/>'
            for n in range(count)
        )
        return data.replace(b"</sheets>", more.encode() + b"</sheets>")

    def links(data: bytes) -> bytes:
        kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
        more = "".join(
            f'<Relationship Id="x{n}" Type="{kind}" Target="{target}"/>' for n in range(count)
        )
        return data.replace(b"</Relationships>", more.encode() + b"</Relationships>")

    return rezip(rezip(BOOK, "xl/workbook.xml", names), "xl/_rels/workbook.xml.rels", links)


def test_the_sheets_are_limited_and_a_part_is_read_once(world: World) -> None:
    many = _sheet_list(readers.MAX_SHEETS, "/xl/worksheets/none.xml")
    assert failure(world, many, "a.xlsx")["code"] == "too_complex"


def test_two_sheets_cannot_share_a_part(world: World) -> None:
    again = _sheet_list(1, "/xl/worksheets/sheet1.xml")
    assert failure(world, again, "a.xlsx")["code"] == "unreadable"


@pytest.mark.parametrize(
    "content",
    [
        csv_bytes([SALES, ["a"] * (readers.MAX_CSV_VALUES + 5)]),
        csv_bytes([SALES, [*["a"] * 600, "\n", *["a"] * 600]]),  # one record on two lines
    ],
)
def test_a_csv_record_with_too_many_values(world: World, content: bytes) -> None:
    assert failure(world, content)["code"] == "too_complex"


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_a_wrong_header_is_refused_before_the_rows_are_read(world: World, fmt: str) -> None:
    rows = [[*SALES, *[f"x{n}" for n in range(40)]], *[["a"] * 44] * 5]
    content = csv_bytes(rows) if fmt == "csv" else xlsx_bytes(rows)
    seen: list[int] = []
    with tenant_context(world.a.tenant), pytest.raises(readers.FileProblem) as caught:
        evaluate(
            Entity.SALES,
            content,
            fmt,
            max_rows=1,  # reading the rows would be `too_many_rows`
            on_progress=lambda done, total: seen.append(done),
        )
    assert (caught.value.code, caught.value.params["columns"][0]) == ("unknown_columns", "x0")
    assert seen == []


def test_one_tag_with_too_many_attributes_is_refused_before_it_is_built() -> None:
    attributes = b"".join(b' a%d=""' % n for n in range(1_000_000))
    source = io.BytesIO(b"<sst><si" + attributes + b"/></sst>")
    with pytest.raises(readers.FileProblem, match="too_complex"):
        readers._XmlScan(readers.MAX_NODES).run(source)
    assert source.tell() < 2 * readers.MAX_TOKEN_BYTES  # stopped long before its end


def test_a_long_text_is_not_mistaken_for_a_long_tag() -> None:
    source = io.BytesIO(b"<sst><si><t>" + b"a" * 5_000_000 + b"</t></si></sst>")
    assert readers._XmlScan(readers.MAX_NODES).run(source) == 3


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_wide_rows_keep_only_what_the_rules_need(fmt: str) -> None:
    rows = [SALES, *[["a"] * 900] * 50]
    content = csv_bytes(rows) if fmt == "csv" else xlsx_bytes(rows)
    table = readers.read_table(content, fmt, max_rows=100, known=lambda text: text in SALES)
    assert {len(row.cells) for row in table.rows} == {len(SALES) + 1}


def test_an_out_of_range_excel_date_is_not_written_to_the_log(
    world: World, recwarn: pytest.WarningsRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    import warnings
    from datetime import datetime

    warnings.simplefilter("always")
    seed_catalog(world.a.tenant)
    book = xlsx_bytes([SALES, [datetime(2026, 1, 2), "I-1", 1]])
    book = rezip(book, SHEET, lambda data: data.replace(b"<v>46024</v>", b"<v>987654321</v>"))
    job = checked(client(world.a), "sales", book, "a.xlsx")
    assert (job["status"], job["invalid_rows"]) == ("ready", 1)
    assert not [w for w in recwarn if "987654321" in str(w.message)]
    assert "987654321" not in caplog.text


def test_running_out_of_memory_is_not_blamed_on_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*args: Any) -> None:
        raise MemoryError

    monkeypatch.setattr(readers, "apply_stylesheet", crash)
    with pytest.raises(MemoryError):
        readers.read_table(BOOK, "xlsx", max_rows=10, known=bool)


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (b"a_x005F_x000D_b", "a_x000D_b"),
        (b"ax005F_b", "ax005F_b"),
        (b"a_x000D_b", "a\rb"),
        (b"a_x0000_b", "a\0b"),
    ],
)
def test_excel_escapes_are_decoded_never_dropped(stored: bytes, expected: str) -> None:
    inline = xlsx_bytes([["name"], ["MARK"]])
    for book, part in ((inline, SHEET), (as_excel(inline), STRINGS)):
        changed = rezip(book, part, lambda data: data.replace(b"MARK", stored))
        table = readers.read_table(changed, "xlsx", max_rows=10, known=bool)
        assert table.rows[0].cells[0].text == expected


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


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("a;=cmd|x!A1;", "a;'=cmd|x!A1;"),
        ('a;"=1"', 'a;"\'=1"'),
        ("a, +1\t@b", "a, '+1\t'@b"),
        ("=1;=1", "'=1;'=1"),
        ("a-1;b=2", "a-1;b=2"),
    ],
)
def test_formula_starts_after_a_list_separator_are_defused(text: str, shown: str) -> None:
    assert spreadsheet_safe(text) == shown


@pytest.mark.parametrize("text", ["=1", "+1", "-1+1", "@a", " =1"])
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
