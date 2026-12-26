"""The error report of a job as a CSV file, safe to open in a spreadsheet."""

from __future__ import annotations

import csv
import io
import re

from django.utils.translation import gettext as _

from .messages import ROW_MESSAGES, render
from .models import ImportJob, ImportRowError
from .serializers import column_label
from .templates import BOM

_PLAIN_NUMBER = r"-?[0-9]+(\.[0-9]+)?"
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def spreadsheet_safe(text: str) -> str:
    """A cell that begins like a formula gets a leading apostrophe, so that opening the report
    never runs what someone put in the uploaded file. Plain negative numbers stay as they are."""
    if text.lstrip().startswith(_FORMULA_STARTS) and not re.fullmatch(_PLAIN_NUMBER, text):
        text = "'" + text
    # Excel may split the file at ";" (the list separator in Spanish), whatever the quotes say.
    return re.sub(r"([;,\t][\s\"']*)([=+\-@])", r"\1'\2", text)


def error_report(job: ImportJob) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([_("Row"), _("Column"), _("Value"), _("Reason")])
    for error in ImportRowError.objects.filter(job=job).order_by("id").iterator():
        writer.writerow(
            [
                error.row,
                column_label(job.entity, error.column),
                spreadsheet_safe(error.value),
                render(ROW_MESSAGES, error.code, error.params),
            ]
        )
    return (BOM + out.getvalue()).encode("utf-8")
