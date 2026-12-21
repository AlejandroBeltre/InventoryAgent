"""Search, ordering and exact-match filters for the catalog lists.

DRF's own backends drop an unknown ordering field and an unparsable filter without a word, so a
typo silently returns a different list. These refuse with a 400 and a stable code instead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.filters import BaseFilterBackend, SearchFilter
from rest_framework.request import Request
from rest_framework.views import APIView

from .api_errors import api_error
from .pagination import parse_positive_int
from .units import ALL_CODES

MAX_SEARCH_CHARS = 100
MAX_SEARCH_TERMS = 5
MAX_ORDERING_TERMS = 3
SEARCH_PARAM = "search"
ORDERING_PARAM = "ordering"


def parse_bool_param(param: str, raw: str) -> bool:
    if raw in ("true", "1"):
        return True
    if raw in ("false", "0"):
        return False
    raise api_error(
        "invalid_filter",
        _("The filter %(param)s must be true or false.") % {"param": param},
        param=param,
    )


def parse_id_param(param: str, raw: str) -> int:
    value = parse_positive_int(raw, max_digits=18)
    if value is None:
        raise api_error(
            "invalid_filter",
            _("The filter %(param)s must be a whole number.") % {"param": param},
            param=param,
        )
    return value


def parse_unit_param(param: str, raw: str) -> str:
    """A unit code of the controlled list, exactly as stored (lowercase, case-sensitive)."""
    if raw not in ALL_CODES:
        raise api_error(
            "invalid_filter",
            _("The filter %(param)s must be one of the allowed unit codes.") % {"param": param},
            param=param,
        )
    return raw


@dataclass(frozen=True)
class QueryFilter:
    """`?<param>=<value>` becomes `queryset.filter(<lookup>=parse(param, value))`."""

    lookup: str
    parse: Callable[[str, str], Any]


class StrictSearchFilter(SearchFilter):
    """`?search=` over the view's `search_fields`; an oversized search is refused."""

    search_param = SEARCH_PARAM

    def get_search_terms(self, request: Request) -> list[str]:
        raw = request.query_params.get(self.search_param, "")
        terms = super().get_search_terms(request)
        if len(raw) > MAX_SEARCH_CHARS or len(terms) > MAX_SEARCH_TERMS:
            raise api_error(
                "invalid_search",
                _("The search text is too long."),
                param=self.search_param,
            )
        return terms


class StrictOrderingFilter(BaseFilterBackend):
    """`?ordering=a,-b` over the view's `ordering_map` (public name -> lookup).

    The primary key is always the last sort key, so a page boundary never reorders rows.
    """

    def filter_queryset(self, request: Request, queryset: Any, view: APIView) -> Any:
        ordering_map: dict[str, str] = view.ordering_map  # type: ignore[attr-defined]
        raw = request.query_params.get(ORDERING_PARAM)
        terms: list[str] = (
            list(view.default_ordering)  # type: ignore[attr-defined]
            if raw is None
            else [t.strip() for t in raw.split(",")]
        )
        if len(terms) > MAX_ORDERING_TERMS:
            raise self._invalid()
        ordering: list[str] = []
        for term in terms:
            descending = term.startswith("-")
            lookup = ordering_map.get(term.removeprefix("-"))
            if lookup is None:
                raise self._invalid()
            ordering.append(f"-{lookup}" if descending else lookup)
        if not any(o.lstrip("-") == "id" for o in ordering):
            ordering.append("id")
        return queryset.order_by(*ordering)

    @staticmethod
    def _invalid() -> Exception:
        return api_error(
            "invalid_ordering",
            _("The ordering is not valid for this list."),
            param=ORDERING_PARAM,
        )
