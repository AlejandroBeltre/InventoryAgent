"""How the texts about an order write a number and a date."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.utils import formats


def number_text(value: Decimal | str | int) -> str:
    """1234.500 as 1,234.5, in both languages: the interface uses the same format (es-419)."""
    text = f"{Decimal(value):,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def date_text(day: str) -> str:
    return str(formats.date_format(date.fromisoformat(day)))
