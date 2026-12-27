"""The request body of an import upload: the file itself, raw (S2-19 review, L1).

The one reviewed exception to the project's JSON-only bodies, used by ImportViewSet alone. It is
not multipart: there is no form parser to attack, and `application/octet-stream` cannot be sent
by a cross-site HTML form. The size is checked before the body is read, and again while reading.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.parsers import BaseParser


@dataclass(frozen=True)
class RawFile:
    content: bytes


class ImportFileTooLarge(ParseError):
    status_code = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    default_detail = _("The file is too large.")
    default_code = "file_too_large"


class ImportUploadBroken(ParseError):
    default_detail = _("The upload was interrupted.")
    default_code = "upload_failed"


class ImportFileParser(BaseParser):
    media_type = "application/octet-stream"

    def parse(  # type: ignore[override]  # DRF passes any object through as request.data
        self, stream: Any, media_type: str | None = None, parser_context: Any = None
    ) -> RawFile:
        limit = int(settings.IMPORT_MAX_FILE_BYTES)
        request = (parser_context or {}).get("request")
        declared = getattr(request, "META", {}).get("CONTENT_LENGTH") or ""
        length = int(declared) if declared.isascii() and declared.isdigit() else None
        if length is not None and length > limit:
            raise ImportFileTooLarge()
        try:
            content = stream.read(limit + 1)
        except (OSError, ValueError) as exc:
            raise ImportUploadBroken() from exc
        if len(content) > limit:
            raise ImportFileTooLarge()
        if length is not None and len(content) != length:
            raise ImportUploadBroken()  # a cut CSV would still parse, with fewer rows
        return RawFile(content)
