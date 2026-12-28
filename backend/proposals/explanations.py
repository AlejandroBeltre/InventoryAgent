"""The explanation of a proposed line, by template, from the numbers stored in its plan (FR-D3).

`explain` reads nothing else, so the same plan always gives the same text. No model writes or
changes a word of it. The text is stored in every language with the line, because it is part of what
the approver sees.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from catalog.units import UNITS
from django.conf import settings
from django.utils import formats, translation
from django.utils.translation import gettext as _

from engine.tiers import TierStatus

from .models import Source


def explain(source: str, inputs: Mapping[str, Any], numbers: Mapping[str, Any]) -> dict[str, str]:
    """{language: text} for a plan with the status ORDER."""
    template = _manual_sentences if source == Source.MANUAL_RULE else _sentences
    texts = {}
    for language, _name in settings.LANGUAGES:
        with translation.override(language):
            texts[language] = " ".join(template(inputs, numbers))
    return texts


def _sentences(inputs: Mapping[str, Any], numbers: Mapping[str, Any]) -> list[str]:
    quantity = Decimal(numbers["quantity"])
    values = {
        "quantity": _number(quantity),
        "unit": UNITS[inputs["stock_unit"]].name(1 if quantity == 1 else 2),
        "packs": _number(numbers["packs"]),
        "pack_size": _number(inputs["pack_size"]),
        "demand_from": _date(numbers["demand_from"]),
        "demand_to": _date(numbers["demand_to"]),
        "expected": _number(numbers["expected_demand"]),
        "service_level": _number(Decimal(inputs["service_level"]) * 100),
        "reorder_point": _number(numbers["reorder_point"]),
        "lead_time": inputs["lead_time_days"],
        "review_period": inputs["review_period_days"],
        "on_hand": _number(inputs["on_hand"]),
        "count_date": _date(inputs["count_date"]),
        "on_order": _number(inputs["on_order"]),
        "shortage": _number(numbers["shortage"]),
        "moq": _number(inputs["moq"]),
        "missing_weeks": numbers["missing_sales_weeks"],
    }
    sentences = [
        _("Order %(quantity)s %(unit)s (%(packs)s × %(pack_size)s)."),
        _(
            "The forecast expects a demand of %(expected)s from %(demand_from)s to %(demand_to)s: "
            "the lead time (days: %(lead_time)s) plus the review period (days: "
            "%(review_period)s), in whole weeks."
        ),
        _("To cover it with a service level of %(service_level)s%%, %(reorder_point)s are needed."),
        _(
            "There are %(on_hand)s in stock (counted on %(count_date)s, plus the movements "
            "recorded since) and %(on_order)s on order, so %(shortage)s are missing."
        ),
    ]
    if numbers["quantity"] != numbers["shortage"]:
        sentences.append(
            _(
                "The quantity is rounded up to whole packs and is at least the minimum order of "
                "%(moq)s."
            )
        )
    if numbers["missing_sales_weeks"]:
        sentences.append(
            _(
                "The latest sales are not imported (weeks: %(missing_weeks)s), so the demand "
                "includes a forecast for those weeks."
            )
        )
    if inputs["tier_status"] == TierStatus.INCONSISTENT_STOCK:
        sentences.append(
            _("Check the stock first: the stock records of this item contradict each other.")
        )
    if inputs["low_confidence"]:
        sentences.append(
            _("Low confidence: this forecast could not be checked against past sales.")
        )
    return [sentence % values for sentence in sentences]


def _manual_sentences(inputs: Mapping[str, Any], numbers: Mapping[str, Any]) -> list[str]:
    quantity = Decimal(numbers["quantity"])
    values = {
        "quantity": _number(quantity),
        "unit": UNITS[inputs["stock_unit"]].name(1 if quantity == 1 else 2),
        "packs": _number(numbers["packs"]),
        "pack_size": _number(inputs["pack_size"]),
        "on_hand": _number(inputs["on_hand"]),
        "count_date": _date(inputs["count_date"]),
        "on_order": _number(inputs["on_order"]),
        "position": _number(numbers["position"]),
        "min_stock": _number(inputs["min_stock"]),
        "max_stock": _number(inputs["max_stock"]),
        "shortage": _number(numbers["shortage"]),
        "moq": _number(inputs["moq"]),
        "above_maximum": _number(numbers["above_maximum"]),
    }
    sentences = [
        _("Order %(quantity)s %(unit)s (%(packs)s × %(pack_size)s)."),
        _(
            "Manual rule: this item does not have enough data for a forecast, so the order "
            "follows the minimum and the maximum set by hand."
        ),
        _(
            "There are %(on_hand)s in stock (counted on %(count_date)s, plus the movements "
            "recorded since) and %(on_order)s on order, together %(position)s. That is below the "
            "minimum of %(min_stock)s, so the order fills up to the maximum of %(max_stock)s: "
            "%(shortage)s are missing."
        ),
    ]
    if numbers["quantity"] != numbers["shortage"]:
        sentences += [
            _(
                "The quantity is rounded up to whole packs and is at least the minimum order of "
                "%(moq)s."
            ),
            _("The stock ends above the maximum by %(above_maximum)s."),
        ]
    if inputs["inconsistent_stock"]:
        sentences.append(
            _("Check the stock first: the stock records of this item contradict each other.")
        )
    return [sentence % values for sentence in sentences]


def _number(value: Decimal | str | int) -> str:
    """1234.500 as 1,234.5, in both languages: the interface uses the same format (es-419)."""
    text = f"{Decimal(value):,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _date(day: str) -> str:
    return str(formats.date_format(date.fromisoformat(day)))
