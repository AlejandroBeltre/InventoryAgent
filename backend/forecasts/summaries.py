"""What the last completed run says about each item, for lists of items (FR-G2).

Lists read one run, never the newest forecast of each item: an item that the run did not cover has
no summary, and one that failed says so. An older forecast is never shown in its place.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from catalog.models import Item
from django.db.models import Exists, OuterRef, Q, Subquery

from engine.forecasting import ForecastStatus
from engine.tiers import Tier, TierReason

from .models import Forecast, ForecastRun

NO_TIER = "none"
NOT_EVALUATED = "NOT_EVALUATED"

TIER_CHOICES = (*(str(tier.value) for tier in Tier), NO_TIER)

# What each `forecast_status` filter asks of the item's forecast. An item can match several.
_FLAGS: dict[str, Q] = {
    ForecastStatus.INSUFFICIENT_DATA.value: Q(status=ForecastStatus.INSUFFICIENT_DATA.value),
    ForecastStatus.FAILED.value: Q(status=ForecastStatus.FAILED.value),
    TierReason.STALE_DATA.value: Q(tier_reasons__contains=[TierReason.STALE_DATA.value]),
    TierReason.INCONSISTENT_STOCK.value: Q(
        tier_reasons__contains=[TierReason.INCONSISTENT_STOCK.value]
    ),
}
FLAG_CHOICES = (*_FLAGS, NOT_EVALUATED)


def _of_item(run: ForecastRun | None) -> Any:
    if run is None:
        return Forecast.objects.none()
    return Forecast.objects.filter(run=run, item=OuterRef("pk"))


def with_tier(items: Any, run: ForecastRun | None) -> Any:
    """Adds `forecast_tier`, to order by."""
    return items.annotate(forecast_tier=Subquery(_of_item(run).order_by("-id").values("tier")[:1]))


def filter_tier(items: Any, run: ForecastRun | None, choice: str) -> Any:
    if choice == NO_TIER:
        return items.filter(~Exists(_of_item(run).filter(tier__isnull=False)))
    return items.filter(Exists(_of_item(run).filter(tier=int(choice))))


def filter_flag(items: Any, run: ForecastRun | None, choice: str) -> Any:
    if choice == NOT_EVALUATED:
        return items.filter(~Exists(_of_item(run)))
    return items.filter(Exists(_of_item(run).filter(_FLAGS[choice])))


def attach(items: Iterable[Item], run: ForecastRun | None) -> None:
    """Sets `run_forecast` on each item: its forecast in the run, or None."""
    rows = list(items)
    found: dict[int, Forecast] = {}
    if run is not None and rows:
        # `inputs` is the whole weekly series, far more than a list shows.
        forecasts = Forecast.objects.filter(run=run, item__in=rows).defer("inputs").order_by("id")
        found = {forecast.item_id: forecast for forecast in forecasts}
    for item in rows:
        item.run_forecast = found.get(item.pk)  # type: ignore[attr-defined]
