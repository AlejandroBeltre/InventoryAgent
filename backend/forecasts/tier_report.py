"""The onboarding report (FR-C5): items per tier, and the data that would raise each one.

It reads what the tier gate stored with a completed run and computes no tier itself, so it always
agrees with the forecasts of that run. It covers the items that are active now. One without a
forecast in the run, because it was added or activated later, is reported as not covered.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from catalog.models import Item
from django.utils.translation import gettext as _

from core.downloads import csv_file, spreadsheet_safe
from engine.forecasting import ForecastStatus
from engine.tiers import Tier

from .messages import ITEM_MESSAGES, NEED_LABELS, TIER_NAMES, TIER_STATUS_NAMES, need_message
from .models import Forecast, ForecastRun

_FIELDS = ("tier", "tier_status", "tier_needs", "demoted_from", "last_data_date")


def _rows(run: ForecastRun) -> list[tuple[str, str, dict[str, Any] | None]]:
    """(SKU, name, outcome) of each active item by SKU. The outcome is None if not covered."""
    outcomes = {
        row["item_id"]: row for row in Forecast.objects.filter(run=run).values("item_id", *_FIELDS)
    }
    items = Item.objects.filter(is_active=True).order_by("sku", "pk")
    return [
        (sku, name, outcomes.get(pk)) for pk, sku, name in items.values_list("pk", "sku", "name")
    ]


def summary(run: ForecastRun) -> dict[str, Any]:
    outcomes = [outcome for _sku, _name, outcome in _rows(run)]
    covered = [outcome for outcome in outcomes if outcome is not None]
    tiers = Counter(outcome["tier"] for outcome in covered)
    needs = Counter(need["code"] for outcome in covered for need in outcome["tier_needs"])
    return {
        "run": run.pk,
        "data_cutoff": run.data_cutoff,
        "total_items": len(outcomes),
        "tiers": [
            {"tier": tier.value, "name": TIER_NAMES[tier], "items": tiers[tier.value]}
            for tier in Tier
        ],
        "failed_items": tiers[None],
        "not_covered_items": len(outcomes) - len(covered),
        "needs": [
            {"code": code, "label": NEED_LABELS[code], "items": items}
            for code, items in sorted(needs.items(), key=lambda pair: (-pair[1], pair[0]))
        ],
    }


def csv_report(run: ForecastRun) -> bytes:
    header = [
        _("SKU"),
        _("Name"),
        _("Tier"),
        _("Tier name"),
        _("Data status"),
        _("Moved down from tier"),
        _("Last sale or stock record"),
        _("What would raise the tier"),
    ]
    rows = [
        [spreadsheet_safe(sku), spreadsheet_safe(name), *_cells(outcome)]
        for sku, name, outcome in _rows(run)
    ]
    return csv_file([header, *rows])


def _cells(outcome: dict[str, Any] | None) -> list[Any]:
    if outcome is None:
        return ["", "", _("Not in this forecast run"), "", "", _("Run the forecast again.")]
    tier = outcome["tier"]
    if tier is None:
        return ["", "", ITEM_MESSAGES[ForecastStatus.FAILED], "", "", ""]
    if tier == Tier.SEASONAL:
        advice = _("Nothing. This is the highest tier.")
    else:
        advice = " ".join(need_message(need) for need in outcome["tier_needs"])
    return [
        tier,
        TIER_NAMES[tier],
        TIER_STATUS_NAMES[outcome["tier_status"]],
        outcome["demoted_from"],
        outcome["last_data_date"],
        advice,
    ]
