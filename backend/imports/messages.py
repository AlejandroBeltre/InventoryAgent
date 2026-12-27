"""The texts for every code an import can report, in the reader's language.

Only the code and its parameters are stored, so the worker's language never matters. The row codes
are the `import.row.*` keys of the approved copy (docs/design/copy); the others are new.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.utils.translation import gettext_lazy as _
from history.models import STOCKOUT_WITH_STOCK

ROW_MESSAGES: dict[str, Any] = {
    "required": _("A required value is missing."),
    "too_long": _("Longer than %(max)s characters."),
    "whitespace": _("Starts or ends with a space."),
    "control_characters": _("Contains a line break or another control character."),
    "invisible_characters": _("Contains an invisible character. Type the value again."),
    "not_text": _(
        "Excel holds this as a number, a date or true/false. Format the cell as text and type "
        "the value again."
    ),
    "decimal_format": _("Not a valid number. Use digits and one decimal point, for example 12.5."),
    "max_decimals": _("More than %(max)s decimals."),
    "max_quantity": _("Above the maximum of %(max)s."),
    "positive_number": _("Must be greater than 0."),
    "negative": _("Negative values are not allowed."),
    "not_integer": _("Not a whole number."),
    "invalid_date": _("Not a valid date. Use YYYY-MM-DD."),
    "date_out_of_range": _("The date must be between %(min)s and %(max)s."),
    "invalid_boolean": _("Write yes or no."),
    "invalid_unit": _("Not an allowed unit. Allowed codes: %(allowed)s."),
    "invalid_choice": _("Not an allowed value. Allowed values: %(allowed)s."),
    "formula": _("The cell holds a formula. Paste its value instead."),
    "excel_error": _("The cell holds an Excel error."),
    "wrong_column_count": _(
        "The row does not have the same number of values as the header. A comma inside a value "
        "may have split it."
    ),
    "net_content_both": _("Net content needs both a quantity and a unit."),
    "received_before_ordered": _("The received date is before the ordered date."),
    "stockout_with_stock": STOCKOUT_WITH_STOCK,
    "unknown_item": _("No item with this SKU exists."),
    "unknown_supplier": _("No supplier with this name exists."),
    "item_inactive": _("This item is inactive."),
    "supplier_inactive": _("This supplier is inactive."),
    "supplier_part_inactive": _("This supplier's part for this item is inactive."),
    "duplicate_in_file": _("Repeats the key of row %(other)s. Keep only one of them."),
    "already_exists": _("A record with this key already exists."),
}

JOB_MESSAGES: dict[str, Any] = {
    "unreadable": _("The file could not be read. Check that it is a valid CSV or Excel file."),
    "invalid_encoding": _(
        "The file is not in UTF-8. In Excel, save it as CSV UTF-8 or as an .xlsx workbook."
    ),
    "too_complex": _(
        "The workbook holds too much content to read safely. Copy the data into the template."
    ),
    "multiple_sheets": _(
        "More than one sheet holds data: %(sheets)s. Keep only the sheet to import."
    ),
    "empty_file": _("The file has no data rows."),
    "missing_header": _("The first row must hold the column names of the template."),
    "too_many_rows": _("The file has more than %(max)s rows. Split it and upload the parts."),
    "missing_columns": _("Required columns are missing: %(columns)s."),
    "unknown_columns": _("These columns are not part of the template: %(columns)s."),
    "duplicate_columns": _("These columns appear more than once: %(columns)s."),
    "no_default_location": _("The organisation has no default location."),
    "stale_preview": _(
        "This preview is out of date because the data changed. No rows were imported. Upload the "
        "file again."
    ),
    "job_failed": _("The import stopped with an error. No rows were imported."),
    "stalled": _("The import stopped responding. No rows were imported."),
    "queue_unavailable": _("The import could not be started. No rows were imported."),
}

WARNING_MESSAGES: dict[str, Any] = {
    "same_file_imported": _("This same file was already imported (import %(import_id)s)."),
    "similar_key": _(
        "%(count)s rows differ from another record only in upper and lower case. First rows: "
        "%(rows)s."
    ),
}


def render(table: Mapping[str, Any], code: str, params: Mapping[str, Any]) -> str:
    """The message of `code`. An unknown code is a KeyError: every code needs a text."""
    shown = {k: ", ".join(map(str, v)) if isinstance(v, list) else v for k, v in params.items()}
    return str(table[code]) % shown
