"""Date grammar and range for history records, shared by the API and the import (S2-05).

Dates are ISO `YYYY-MM-DD` and nothing else: no time, no whitespace, no other separators, no
compact form. A history date must also be plausible: not before 1900-01-01 and not after today
plus 365 days (a typo such as year 2205 is refused instead of being stored).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from django.utils import timezone

ISO_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
MIN_HISTORY_DATE = date(1900, 1, 1)
MAX_FUTURE_DAYS = 365


def parse_iso_date(text: str) -> date:
    """`YYYY-MM-DD` (ASCII digits, a real calendar date) or ValueError."""
    if not re.fullmatch(ISO_DATE, text):
        raise ValueError("not an ISO date")
    return date.fromisoformat(text)


def max_history_date(today: date | None = None) -> date:
    return (today or timezone.localdate()) + timedelta(days=MAX_FUTURE_DAYS)


def in_history_range(value: date) -> bool:
    return MIN_HISTORY_DATE <= value <= max_history_date()
