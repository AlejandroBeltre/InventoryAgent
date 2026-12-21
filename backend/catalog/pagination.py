"""Explicit, bounded pagination (FR-G1). Bad input is refused, never silently corrected.

DRF's PageNumberPagination quietly falls back to the default size for a bad `page_size`, clamps
a big one and answers 404 for a bad page. Here every one of those is a 400 with a code.
"""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import NotFound
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.views import APIView

from .api_errors import api_error

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
MAX_PAGE_NUMBER_DIGITS = 9


def parse_positive_int(raw: str, *, max_digits: int) -> int | None:
    """A plain decimal integer >= 1 of at most `max_digits` digits, or None."""
    if not (raw.isascii() and raw.isdigit()) or len(raw) > max_digits:
        return None
    value = int(raw)
    return value if value >= 1 else None


class CatalogPagination(PageNumberPagination):
    page_size = DEFAULT_PAGE_SIZE
    page_size_query_param = "page_size"
    max_page_size = MAX_PAGE_SIZE
    page_query_param = "page"

    def get_page_size(self, request: Request) -> int:
        raw = request.query_params.get(self.page_size_query_param)
        if raw is None:
            return self.page_size
        size = parse_positive_int(raw, max_digits=4)
        if size is None or size > self.max_page_size:
            raise api_error(
                "invalid_page_size",
                _("The page size must be a whole number between 1 and %(max)d.")
                % {"max": self.max_page_size},
                param=self.page_size_query_param,
            )
        return size

    def paginate_queryset(
        self, queryset: Any, request: Request, view: APIView | None = None
    ) -> list[Any] | None:
        raw = request.query_params.get(self.page_query_param)
        if raw is not None and parse_positive_int(raw, max_digits=MAX_PAGE_NUMBER_DIGITS) is None:
            raise self._invalid_page()
        try:
            return super().paginate_queryset(queryset, request, view)
        except NotFound:
            raise self._invalid_page() from None

    def _invalid_page(self) -> Exception:
        return api_error(
            "invalid_page",
            _("The page does not exist."),
            param=self.page_query_param,
        )
