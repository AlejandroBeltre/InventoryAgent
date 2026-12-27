"""Strict list filters for the history endpoints: ISO dates and fixed choices.

Same rule as the catalog filters: a value that does not parse is a 400 with a stable code, never
a silently ignored filter.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from catalog.api_errors import api_error
from catalog.filters import QueryFilter, parse_bool_param, parse_id_param
from django.utils.translation import gettext_lazy as _

from .validation import parse_iso_date

DATE_FROM = "date_from"
DATE_TO = "date_to"


def parse_date_param(param: str, raw: str) -> date:
    """`YYYY-MM-DD` only (a real calendar date). The plausible-range rule is for stored values,
    not for filters: a filter outside the range simply matches nothing."""
    try:
        return parse_iso_date(raw)
    except ValueError:
        raise api_error(
            "invalid_filter",
            _("The filter %(param)s must be a date in the format YYYY-MM-DD.") % {"param": param},
            param=param,
        ) from None


def parse_not_received(param: str, raw: str) -> bool:
    """`received=true` means the received date is NOT null."""
    return not parse_bool_param(param, raw)


@dataclass(frozen=True)
class ChoiceParser:
    """Parses a filter that takes one of fixed `choices` (the OpenAPI schema lists them)."""

    choices: tuple[str, ...]

    def __call__(self, param: str, raw: str) -> str:
        if raw not in self.choices:
            raise api_error(
                "invalid_filter",
                _("The filter %(param)s must be one of: %(choices)s.")
                % {"param": param, "choices": ", ".join(self.choices)},
                param=param,
            )
        return raw


def choice_param(choices: tuple[str, ...]) -> ChoiceParser:
    return ChoiceParser(choices)


def date_range_filters(field: str) -> dict[str, QueryFilter]:
    """`date_from` and `date_to` (both inclusive) over the date column `field`."""
    return {
        DATE_FROM: QueryFilter(f"{field}__gte", parse_date_param),
        DATE_TO: QueryFilter(f"{field}__lte", parse_date_param),
    }


def item_location_filters() -> dict[str, QueryFilter]:
    return {
        "item": QueryFilter("item_id", parse_id_param),
        "location": QueryFilter("location_id", parse_id_param),
    }


def check_date_range_order(params: Any) -> None:
    """date_from later than date_to is a 400, not an empty list that looks like 'no data'."""
    if DATE_FROM in params and DATE_TO in params:
        start = parse_date_param(DATE_FROM, params[DATE_FROM])
        end = parse_date_param(DATE_TO, params[DATE_TO])
        if start > end:
            raise api_error(
                "invalid_filter",
                _("date_from cannot be later than date_to."),
                param=DATE_FROM,
            )
