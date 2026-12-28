"""The error report of a job as a CSV file, safe to open in a spreadsheet."""

from __future__ import annotations

from django.utils.translation import gettext as _

from core.downloads import csv_file, spreadsheet_safe

from .messages import ROW_MESSAGES, render
from .models import ImportJob, ImportRowError
from .serializers import column_label


def error_report(job: ImportJob) -> bytes:
    rows: list[list[object]] = [[_("Row"), _("Column"), _("Value"), _("Reason")]]
    for error in ImportRowError.objects.filter(job=job).order_by("id").iterator():
        rows.append(
            [
                error.row,
                column_label(job.entity, error.column),
                spreadsheet_safe(error.value),
                render(ROW_MESSAGES, error.code, error.params),
            ]
        )
    return csv_file(rows)
