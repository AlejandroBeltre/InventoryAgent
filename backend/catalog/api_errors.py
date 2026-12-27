"""Error helper for the catalog API: every failure is {"code", "detail", ...}.

The body shape is the one `accounts.errors.api_exception_handler` (the project's DRF exception
handler) builds from `.detail`, the error code and an optional `.extra` dict.
"""

from __future__ import annotations

from typing import Any

from rest_framework import status
from rest_framework.exceptions import APIException


class ApiError(APIException):
    """An error with an explicit machine-readable code, HTTP status and extra response keys."""

    def __init__(
        self,
        code: str,
        detail: Any,
        *,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(str(detail), code)
        self.status_code = status_code
        self.extra = extra or {}
        self.response_headers = headers or {}


def api_error(
    code: str, detail: Any, *, status_code: int = status.HTTP_400_BAD_REQUEST, **extra: Any
) -> ApiError:
    """An exception whose response body is {"code": code, "detail": detail, **extra}."""
    return ApiError(code, detail, status_code=status_code, extra=extra)
