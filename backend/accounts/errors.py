"""Machine-readable error responses (loud failure, S2-01).

Every failure of an API view has the shape {"code": <stable string>, "detail": <localised
text>} plus optional extra keys (`errors` for field problems, `retry_after` in seconds).
Clients branch on `code`, people read `detail`. Nothing here hides an exception: unknown
errors still surface as 500s.
"""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler


class AuthApiError(APIException):
    """An error with an explicit code, status and optional extra response keys."""

    def __init__(
        self,
        code: str,
        detail: Any,
        *,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail, code)
        self.status_code = status_code
        self.extra = extra or {}
        self.response_headers = headers or {}


def error_response(
    code: str, detail: Any, status_code: int, *, headers: dict[str, str] | None = None, **extra: Any
) -> Response:
    body: dict[str, Any] = {"code": code, "detail": str(detail), **extra}
    return Response(body, status=status_code, headers=headers)


def api_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """DRF's handler, with every body reshaped to {code, detail, ...}."""
    response = drf_exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, ValidationError):
        response.data = {
            "code": "invalid_request",
            "detail": str(_("The request is invalid.")),
            "errors": exc.get_full_details(),
        }
    elif isinstance(exc, APIException):
        codes = exc.get_codes()
        body: dict[str, Any] = {
            "code": codes if isinstance(codes, str) else exc.default_code,
            "detail": str(exc.detail),
        }
        body.update(getattr(exc, "extra", {}))
        response.data = body
        for name, value in getattr(exc, "response_headers", {}).items():
            response[name] = value
    else:  # Http404 and PermissionDenied converted by DRF keep a plain detail
        response.data = {"code": "error", "detail": str(response.data.get("detail", ""))}
    return response
