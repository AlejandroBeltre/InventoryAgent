"""Read an uploaded CSV or XLSX file into rows of cells. Nothing is interpreted beyond what the
file says, and what is ambiguous is reported instead of guessed.

Uploaded files are hostile input. For XLSX (a zip of XML) every part is first streamed through
expat, which keeps nothing in memory, and refused when it declares a DTD (entity expansion) or
holds more elements than a real import needs; only then does openpyxl build objects from it.
openpyxl's own row padding is avoided, because one cell in the last Excel column would make it
create 16,384 cells for every row.
"""

from __future__ import annotations

import csv
import io
import logging
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from xml.etree.ElementTree import iterparse
from xml.parsers import expat

from celery.exceptions import SoftTimeLimitExceeded
from openpyxl import load_workbook
from openpyxl.worksheet._reader import ROW_TAG, WorkSheetParser

logger = logging.getLogger(__name__)

MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 1000
MAX_NODES = 5_000_000  # elements plus attributes in the whole workbook
MAX_SMALL_PART_NODES = 300_000  # in any part other than a sheet or the shared strings
MAX_SHEET_ROW = 1_048_576  # the last row Excel has
MAX_ROW_NODES = 20_000  # the same inside one row, which is held in memory at once
DELIMITERS = (",", ";", "\t")
# A number under these formats is shown as its plain digits, so it can be read as text (a SKU).
PLAIN_NUMBER_FORMATS = frozenset({"General", "0", "@"})
MAX_EXACT_INTEGER = 10**15  # Excel keeps 15 significant digits


class FileProblem(Exception):
    """The whole file is refused. `code` is a key of messages.JOB_MESSAGES."""

    def __init__(self, code: str, **params: Any) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


@dataclass(frozen=True, slots=True)
class Cell:
    """One value as the file holds it. `text` is what an error report shows.

    `value` is a str, Decimal, bool or datetime, or None when `problem` says why there is none.
    `plain` marks a number that Excel shows as its plain digits.
    """

    value: str | Decimal | bool | datetime | None
    text: str
    problem: str = ""
    plain: bool = False


@dataclass(slots=True)
class Row:
    number: int  # the header is row 1
    cells: dict[int, Cell]  # by column index; blank cells are absent
    width: int | None = None  # how many values a CSV row has; None for XLSX


@dataclass(slots=True)
class Table:
    header: dict[int, str]
    rows: list[Row] = field(default_factory=list)
    blank_rows: int = 0


def read_table(content: bytes, file_format: str, *, max_rows: int, known: Any) -> Table:
    """`known(header_text)` says whether a header is a template column; it finds the CSV
    delimiter."""
    if file_format == "csv":
        source = _csv_rows(content, known)
    else:
        source = _xlsx_rows(content)
    header: Row | None = None
    table = Table(header={})
    for row in source:
        if header is None:
            if not row.cells:
                raise FileProblem("missing_header")
            header = row
            table.header = {i: cell.text for i, cell in row.cells.items()}
        elif not row.cells:
            table.blank_rows += 1
        elif len(table.rows) == max_rows:
            raise FileProblem("too_many_rows", max=max_rows)
        else:
            table.rows.append(row)
    if header is None or not table.rows:
        raise FileProblem("empty_file")
    return table


# ---- CSV ----------------------------------------------------------------------------------------


def _csv_records(text: str, delimiter: str) -> Iterator[list[str]]:
    try:
        yield from csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    except csv.Error:
        raise FileProblem("unreadable") from None


def _csv_rows(content: bytes, known: Any) -> Iterator[Row]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileProblem("invalid_encoding") from None
    if "\0" in text:
        raise FileProblem("unreadable")

    def recognised(delimiter: str) -> int:
        return sum(map(known, next(_csv_records(text, delimiter), [])))

    delimiter = max(DELIMITERS, key=recognised)  # the first one wins a tie
    for number, record in enumerate(_csv_records(text, delimiter), start=1):
        cells = {i: Cell(value, value) for i, value in enumerate(record) if value != ""}
        yield Row(number, cells, len(record))


# ---- XLSX ---------------------------------------------------------------------------------------


class _XmlScan:
    """Counts the nodes (elements and attributes) of one XML part without building it."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.spent = 0
        self.row: int | None = None  # nodes in the open row; None outside one
        self.root = ""

    def start(self, name: str, attributes: dict[str, str]) -> None:
        tag = name.rpartition(" ")[2]
        if not self.root:
            self.root = tag
            if tag not in ("worksheet", "sst"):  # openpyxl holds the whole part in memory
                self.budget = min(self.budget, MAX_SMALL_PART_NODES)
        nodes = 1 + len(attributes)
        self.spent += nodes
        if self.row is not None:
            self.row += nodes
        elif tag == "row":
            self.row = nodes
        if self.spent > self.budget or (self.row or 0) > MAX_ROW_NODES:
            raise FileProblem("too_complex")

    def end(self, name: str) -> None:
        if name.rpartition(" ")[2] == "row":
            self.row = None

    def doctype(self, *_: Any) -> None:
        raise FileProblem("unreadable")

    def run(self, source: Any) -> int:
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.StartDoctypeDeclHandler = self.doctype
        try:
            while chunk := source.read(64 * 1024):
                parser.Parse(chunk, False)
            parser.Parse(b"", True)
        except expat.ExpatError:
            pass  # not XML (a picture) or broken: openpyxl stops at the same place if it reads it
        return self.spent


def _check_archive(content: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        entries = archive.infolist()
        if (
            len(entries) > MAX_ZIP_ENTRIES
            or sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES
        ):
            raise FileProblem("too_complex")
        budget = MAX_NODES
        for entry in entries:
            with archive.open(entry) as source:
                budget -= _XmlScan(budget).run(source)


class _RowParser(WorkSheetParser):  # type: ignore[misc]
    """openpyxl's cell parsing (dates, shared strings), without the rest of the sheet."""

    def parse_formula(self, element: Any) -> str:
        return "="  # only its presence matters; translating shared formulas is slow

    def rows(self) -> Iterator[tuple[int, list[dict[str, Any]]]]:
        in_row = False
        # _check_archive has refused DTDs and bounded the size of a row.
        for event, element in iterparse(self.source, ("start", "end")):  # noqa: S314
            if event == "start":
                in_row = in_row or element.tag == ROW_TAG
            elif element.tag == ROW_TAG:
                yield self.parse_row(element)
                element.clear()
                in_row = False
            elif not in_row:
                element.clear()


def _number_text(value: int | float) -> str:
    # repr() of a float is its shortest exact form: 1.1000000000000001 in the file is 1.1.
    number = Decimal(repr(value))
    return format(number, "f") if number.is_finite() else str(number)


def _xlsx_cell(raw: dict[str, Any], number_format: str) -> Cell | None:
    value, kind = raw["value"], raw["data_type"]
    if kind == "f":
        return Cell(None, "=", problem="formula")
    if value is None or value == "":
        return None
    if kind == "e":
        return Cell(None, str(value), problem="excel_error")
    if isinstance(value, bool):
        return Cell(value, "true" if value else "false")
    if isinstance(value, int | float):
        text = _number_text(value)
        plain = (
            isinstance(value, int)
            and abs(value) < MAX_EXACT_INTEGER
            and number_format in PLAIN_NUMBER_FORMATS
        )
        return Cell(Decimal(text), text, plain=plain)
    if isinstance(value, datetime):
        midnight = (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0)
        return Cell(value, value.date().isoformat() if midnight else value.isoformat(" "))
    if isinstance(value, date):
        return Cell(datetime(value.year, value.month, value.day), value.isoformat())  # noqa: DTZ001
    if isinstance(value, str):
        return Cell(value, value)
    return Cell(None, str(value), problem="invalid_date")  # a time or a duration


def _sheet_rows(workbook: Any, sheet: Any) -> Iterator[Row]:
    formats: dict[int, str] = {}

    def number_format(style: int) -> str:
        if style not in formats:
            from openpyxl.cell.read_only import ReadOnlyCell

            formats[style] = ReadOnlyCell(sheet, 1, 1, None, style_id=style).number_format
        return formats[style]

    with sheet._get_source() as source:
        parser = _RowParser(
            source,
            sheet._shared_strings,
            epoch=workbook.epoch,
            date_formats=workbook._date_formats,
            timedelta_formats=workbook._timedelta_formats,
        )
        last = 0
        for number, raw_cells in parser.rows():
            if not last < number <= MAX_SHEET_ROW:
                raise FileProblem("unreadable")
            cells: dict[int, Cell] = {}
            seen: set[int] = set()
            for raw in raw_cells:
                if raw["column"] in seen or raw["row"] != number:
                    raise FileProblem("unreadable")  # two values for one cell
                seen.add(raw["column"])
                cell = _xlsx_cell(raw, number_format(raw["style_id"]))
                if cell is not None:
                    cells[raw["column"] - 1] = cell
            for blank in range(last + 1, number if cells else last + 1):
                yield Row(blank, {})
            if cells:
                last = number
                yield Row(number, cells)


def _xlsx_rows(content: bytes) -> Iterator[Row]:
    from .entities import instruction_sheet_titles

    try:
        _check_archive(content)
        workbook = load_workbook(io.BytesIO(content), read_only=True, keep_links=False)
        titles = instruction_sheet_titles()
        filled = [
            sheet
            for sheet in workbook.worksheets
            if sheet.title not in titles and next(_sheet_rows(workbook, sheet), None) is not None
        ]
        if len(filled) > 1:
            raise FileProblem("multiple_sheets", sheets=[s.title[:31] for s in filled[:10]])
        if filled:
            yield from _sheet_rows(workbook, filled[0])
    except (FileProblem, SoftTimeLimitExceeded, GeneratorExit):
        raise
    except Exception as exc:
        # openpyxl raises many types for a damaged file. The message may quote cell values.
        logger.info("xlsx import file refused: %s", type(exc).__name__)
        raise FileProblem("unreadable") from None
