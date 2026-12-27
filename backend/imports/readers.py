"""Read an uploaded CSV or XLSX file into rows of cells. Nothing is interpreted beyond what the
file says, and what is ambiguous is reported instead of guessed.

Uploaded files are hostile input. An XLSX is a zip of XML parts, and openpyxl opens them only
through `_Archive`: each part is first streamed through expat, which keeps nothing in memory, and
refused when it declares a DTD (entity expansion) or holds more elements than a real import needs.
The limit follows from how a part is about to be read, never from its name or its content.
Sheets and strings are then read one row or string at a time, and a row keeps only the cells under
the header, so the size of a file bounds the memory it can take.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import warnings
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from xml.etree.ElementTree import iterparse
from xml.parsers import expat

from celery.exceptions import SoftTimeLimitExceeded
from openpyxl.cell.text import Text
from openpyxl.reader.excel import ExcelReader
from openpyxl.styles.numbers import BUILTIN_FORMATS, BUILTIN_FORMATS_MAX_SIZE
from openpyxl.styles.stylesheet import apply_stylesheet
from openpyxl.worksheet._reader import ROW_TAG, WorkSheetParser
from openpyxl.xml.constants import SHARED_STRINGS, SHEET_MAIN_NS

logger = logging.getLogger(__name__)

MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 1000
MAX_NODES = 5_000_000  # elements plus attributes in the whole workbook
MAX_PART_NODES = 100_000  # in a part that openpyxl holds in memory as a whole
MAX_TOKEN_BYTES = 1024 * 1024  # one start tag with its attributes, which expat builds first
MAX_ITEM_NODES = 20_000  # in one row or one string, also held as a whole
MAX_DEPTH = 100  # nested elements
MAX_SHEETS = 50
MAX_SHEET_ROW = 1_048_576  # the last row Excel has
MAX_CSV_VALUES = 1000  # in one record
MAX_VALUE_CHARS = 300
STRING_TAG = f"{{{SHEET_MAIN_NS}}}si"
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


def printable(text: str) -> str:
    """A cell value as an error report shows it: control characters escaped, long text cut."""
    shown = "".join(
        ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in text[:MAX_VALUE_CHARS]
    )
    return shown + "…" if len(text) > MAX_VALUE_CHARS else shown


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


def read_table(
    content: bytes,
    file_format: str,
    *,
    max_rows: int,
    known: Callable[[str], bool],
    check_header: Callable[[dict[int, str]], Any] = lambda header: None,
) -> Table:
    """`known(header_text)` says whether a header is a template column; it finds the CSV
    delimiter. `check_header` refuses a wrong header before any row is read, so the template also
    bounds how many cells each row keeps."""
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
            check_header(table.header)
        elif not row.cells:
            table.blank_rows += 1
        elif len(table.rows) == max_rows:
            raise FileProblem("too_many_rows", max=max_rows)
        else:
            row.cells = _under(table.header, row.cells)
            table.rows.append(row)
    if header is None or not table.rows:
        raise FileProblem("empty_file")
    return table


def _under(header: dict[int, str], cells: dict[int, Cell]) -> dict[int, Cell]:
    """The cells under a header and, so that the row is refused, the first one that is not."""
    if cells.keys() <= header.keys():
        return cells
    stray = min(cells.keys() - header.keys())
    return {i: cell for i, cell in cells.items() if i in header or i == stray}


# ---- CSV ----------------------------------------------------------------------------------------


def _csv_records(text: str, delimiter: str) -> Iterator[list[str]]:
    def lines() -> Iterator[str]:
        for line in io.StringIO(text, newline=""):
            if line.count(delimiter) > MAX_CSV_VALUES:  # before the reader splits it
                raise FileProblem("too_complex")
            yield line

    try:
        yield from csv.reader(lines(), delimiter=delimiter, strict=True)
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
        try:
            return sum(map(known, next(_csv_records(text, delimiter), [])))
        except FileProblem:
            return -1  # raised again below if this delimiter is the one

    delimiter = max(DELIMITERS, key=recognised)  # the first one wins a tie
    for number, record in enumerate(_csv_records(text, delimiter), start=1):
        if len(record) > MAX_CSV_VALUES:
            raise FileProblem("too_complex")
        cells = {i: Cell(value, value) for i, value in enumerate(record) if value != ""}
        yield Row(number, cells, len(record))


# ---- XLSX ---------------------------------------------------------------------------------------


class _XmlScan:
    """Counts the nodes (elements and attributes) of one XML part without building it.

    The namespace separator is ElementTree's own, so that expat accepts and refuses exactly the
    documents that openpyxl's parser does.
    """

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.spent = 0
        self.depth = 0
        self.item_depth = 0  # of the open row or string; 0 outside one
        self.item_nodes = 0

    def start(self, name: str, attributes: dict[str, str]) -> None:
        self.depth += 1
        nodes = 1 + len(attributes)
        self.spent += nodes
        if not self.item_depth and name.rpartition("}")[2] in ("row", "si"):
            self.item_depth, self.item_nodes = self.depth, 0
        if self.item_depth:
            self.item_nodes += nodes
        if self.spent > self.budget or self.item_nodes > MAX_ITEM_NODES or self.depth > MAX_DEPTH:
            raise FileProblem("too_complex")

    def end(self, name: str) -> None:
        if self.depth == self.item_depth:
            self.item_depth = self.item_nodes = 0
        self.depth -= 1

    def doctype(self, *_: Any) -> None:
        raise FileProblem("unreadable")

    def run(self, source: Any) -> int:
        parser = expat.ParserCreate(namespace_separator="}")
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.StartDoctypeDeclHandler = self.doctype
        fed = 0
        try:
            while chunk := source.read(64 * 1024):
                parser.Parse(chunk, False)
                fed += len(chunk)
                if fed - max(parser.CurrentByteIndex, 0) > MAX_TOKEN_BYTES:
                    raise FileProblem("too_complex")  # still inside one unfinished token
            parser.Parse(b"", True)
        except expat.ExpatError:
            raise FileProblem("unreadable") from None
        return self.spent


class _Archive(zipfile.ZipFile):
    """A workbook's zip file. Opening a part scans it first, whoever opens it."""

    def __init__(self, content: bytes) -> None:
        super().__init__(io.BytesIO(content))
        entries = self.infolist()
        if (
            len(entries) > MAX_ZIP_ENTRIES
            or sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES
        ):
            raise FileProblem("too_complex")
        self.budget = MAX_NODES
        self.scanned: set[tuple[str, bool]] = set()

    def _scan(self, name: str, streamed: bool) -> None:
        if (name, streamed) in self.scanned:
            return
        with super().open(name) as source:
            limit = self.budget if streamed else min(self.budget, MAX_PART_NODES)
            self.budget -= _XmlScan(limit).run(source)
        self.scanned.add((name, streamed))

    def open(self, name: Any, *args: Any, **kwargs: Any) -> Any:
        """Also behind `read`. For a part that is held in memory as a whole."""
        self._scan(name if isinstance(name, str) else name.filename, False)
        return super().open(name, *args, **kwargs)

    def open_streamed(self, name: str) -> Any:
        """For a part that is read one row or string at a time, with `_elements`."""
        self._scan(name, True)
        return super().open(name)


def _elements(source: Any, tag: str) -> Iterator[Any]:
    """Every outermost element `tag`, dropping each element that was read."""
    parents: list[Any] = []
    inside = 0
    for event, element in iterparse(source, ("start", "end")):  # noqa: S314  # see _XmlScan
        if event == "start":
            parents.append(element)
            inside += element.tag == tag
            continue
        parents.pop()
        if element.tag == tag:
            inside -= 1
            if not inside:
                yield element
        if not inside and parents:
            parents[-1].remove(element)


class _WorkbookReader(ExcelReader):  # type: ignore[misc]
    """openpyxl's reading of the parts that matter here: strings, sheet names and styles."""

    def __init__(self, archive: _Archive) -> None:
        super().__init__(io.BytesIO(_EMPTY_ZIP), read_only=True, keep_links=False)
        self.archive = archive
        self.valid_files = archive.namelist()

    def read_strings(self) -> None:
        # openpyxl's own function also deletes the text "x005F_", which would change a value.
        part = self.package.find(SHARED_STRINGS)
        if part is not None:
            with self.archive.open_streamed(part.PartName[1:]) as source:
                self.shared_strings = [
                    Text.from_tree(node).content for node in _elements(source, STRING_TAG)
                ]

    def read(self) -> None:
        self.read_manifest()
        self.read_strings()
        self.read_workbook()
        apply_stylesheet(self.archive, self.wb)

    def sheets(self) -> list[tuple[str, str]]:
        """The title and the part of each worksheet. Chart sheets hold no cells."""
        if len(self.parser.sheets) > MAX_SHEETS:
            raise FileProblem("too_complex")
        found = [
            (sheet.name, rel.target)
            for sheet, rel in self.parser.find_sheets()
            if "chartsheet" not in rel.Type and rel.target in self.valid_files
        ]
        if len({part for _, part in found}) != len(found):
            raise FileProblem("unreadable")  # a part that is listed twice is read twice
        return found


_EMPTY_ZIP = b"PK\x05\x06" + b"\0" * 18


class _RowParser(WorkSheetParser):  # type: ignore[misc]
    """openpyxl's cell parsing (dates, shared strings), without the rest of the sheet."""

    def parse_formula(self, element: Any) -> str:
        return "="  # only its presence matters; translating shared formulas is slow

    def rows(self) -> Iterator[tuple[int, list[dict[str, Any]]]]:
        for element in _elements(self.source, ROW_TAG):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # they quote cell values, and end up in the log
                parsed = self.parse_row(element)
            yield parsed


def _unescape(text: str) -> str:
    """Excel writes a character that XML cannot hold as _xHHHH_, and "_x" itself as _x005F_x."""
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda found: chr(int(found[1], 16)), text)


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
        text = _unescape(value)
        return Cell(text, text)
    return Cell(None, str(value), problem="invalid_date")  # a time or a duration


def _sheet_rows(reader: _WorkbookReader, part: str) -> Iterator[Row]:
    workbook = reader.wb
    formats: dict[int, str] = {}

    def number_format(style: int) -> str:
        if style not in formats:
            code = workbook._cell_styles[style].numFmtId
            formats[style] = (
                BUILTIN_FORMATS.get(code, "General")
                if code < BUILTIN_FORMATS_MAX_SIZE
                else workbook._number_formats[code - BUILTIN_FORMATS_MAX_SIZE]
            )
        return formats[style]

    with reader.archive.open_streamed(part) as source:
        parser = _RowParser(
            source,
            reader.shared_strings,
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
        reader = _WorkbookReader(_Archive(content))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            reader.read()
            sheets = reader.sheets()
        titles = instruction_sheet_titles()
        filled = [
            (title, part)
            for title, part in sheets
            if title not in titles and next(_sheet_rows(reader, part), None) is not None
        ]
        if len(filled) > 1:
            names = [printable(title[:31]) for title, _ in filled[:10]]
            raise FileProblem("multiple_sheets", sheets=names)
        if filled:
            yield from _sheet_rows(reader, filled[0][1])
    except (FileProblem, SoftTimeLimitExceeded, GeneratorExit, MemoryError):
        raise
    except Exception as exc:
        # openpyxl raises many types for a damaged file. The message may quote cell values.
        logger.info("xlsx import file refused: %s", type(exc).__name__)
        raise FileProblem("unreadable") from None
