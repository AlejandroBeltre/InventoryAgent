"""Files that the API sends for download, and what makes a CSV safe to open in a spreadsheet."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Sequence
from typing import Any

from django.http import HttpResponse
from rest_framework.negotiation import BaseContentNegotiation
from rest_framework.request import Request

CSV_TYPE = "text/csv"
BOM = "\ufeff"  # Excel reads a CSV as UTF-8 only with it

_PLAIN_NUMBER = r"-?[0-9]+(\.[0-9]+)?"
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


class AnyAcceptNegotiation(BaseContentNegotiation):
    """A download answers with its file, and its errors with JSON, whatever Accept asks for."""

    def select_parser(self, request: Request, parsers: Any) -> Any:
        return parsers[0] if parsers else None

    def select_renderer(
        self, request: Request, renderers: Any, format_suffix: str | None = None
    ) -> Any:
        return renderers[0], renderers[0].media_type


def file_response(content: bytes, content_type: str, name: str) -> HttpResponse:
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response


def spreadsheet_safe(text: str) -> str:
    """A cell that begins like a formula gets a leading apostrophe, so that opening the file
    never runs what someone put in the data. Plain negative numbers stay as they are."""
    if text.lstrip().startswith(_FORMULA_STARTS) and not re.fullmatch(_PLAIN_NUMBER, text):
        text = "'" + text
    # Excel may split the file at ";" (the list separator in Spanish), whatever the quotes say.
    return re.sub(r"([;,\t][\s\"']*)([=+\-@])", r"\1'\2", text)


def csv_file(rows: Iterable[Sequence[Any]]) -> bytes:
    """The caller passes text that people typed through `spreadsheet_safe` first."""
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return (BOM + out.getvalue()).encode("utf-8")
