"""The downloadable template of each entity, as CSV or XLSX, with headers in the active language."""

from __future__ import annotations

import csv
import io

from catalog.units import UNITS
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from .entities import COLUMNS, Column, instruction_sheet_title
from .models import Entity

BOM = "\ufeff"  # Excel reads a CSV as UTF-8 only with it
FORMATTED_ROWS = 1000  # rows whose cells are prepared as text
BOLD = Font(bold=True)
WRAP = Alignment(wrap_text=True, vertical="top")


def csv_template(entity: Entity) -> bytes:
    out = io.StringIO()
    csv.writer(out).writerow([column.label() for column in COLUMNS[entity]])
    return (BOM + out.getvalue()).encode("utf-8")


def _allowed(column: Column) -> str:
    if column.kind != "choice":
        return ""
    names = [f"{c} ({UNITS[c].name(1)})" if c in UNITS else str(c) for c in column.allowed]
    return ", ".join(names)


def xlsx_template(entity: Entity) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = _("Data")
    guide = workbook.create_sheet(instruction_sheet_title())
    guide.append([_("Column"), _("Required"), _("How to fill it in"), _("Allowed codes")])
    for index, column in enumerate(COLUMNS[entity], start=1):
        head = sheet.cell(1, index, column.label())
        head.font = BOLD
        sheet.column_dimensions[get_column_letter(index)].width = 24
        if column.kind in ("text", "date"):
            # As text, Excel keeps a SKU's leading zeros and does not reformat a date.
            for row in range(2, FORMATTED_ROWS + 2):
                sheet.cell(row, index).number_format = "@"
        guide.append(
            [
                column.label(),
                _("Yes") if column.required else _("No"),
                column.hint(),
                _allowed(column),
            ]
        )
    sheet.freeze_panes = "A2"
    for letter, width in (("A", 24), ("B", 12), ("C", 60), ("D", 60)):
        guide.column_dimensions[letter].width = width
    for cells in guide.iter_rows():
        for cell in cells:
            cell.alignment = WRAP
            if cell.row == 1:
                cell.font = BOLD
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()
