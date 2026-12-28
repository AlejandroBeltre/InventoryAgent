"""What a forecast run says about itself and about each item, in the reader's language."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from django.utils import formats
from django.utils.translation import gettext_lazy as _

from engine.forecasting import ForecastStatus
from engine.tiers import NeedCode, Tier, TierStatus

from .models import RunError

RUN_MESSAGES: dict[str, Any] = {
    RunError.NO_DEFAULT_LOCATION: _("The organisation has no default location."),
    RunError.NO_ACTIVE_ITEMS: _("There are no active items to forecast."),
    RunError.NO_FORECASTS: _("No item got a forecast, and at least one failed with an error."),
    RunError.RUN_FAILED: _("The forecast run stopped with an error."),
    RunError.TIMED_OUT: _("The forecast run took too long and was stopped."),
    RunError.STALLED: _("The forecast run stopped responding."),
    RunError.QUEUE_UNAVAILABLE: _("The forecast run could not be started."),
}

# "Weeks: x" avoids a plural.
MISSING_SALES = _(
    "No sales are recorded from %(first)s to %(last)s (weeks: %(weeks)s). The forecast starts on "
    "%(first)s and does not count these weeks as zero sales. Import the missing sales and run the "
    "forecast again."
)

ITEM_MESSAGES: dict[str, Any] = {
    ForecastStatus.INSUFFICIENT_DATA: _("There is not enough data to forecast this item."),
    ForecastStatus.FAILED: _("The forecast of this item failed with an error."),
}

TIER_NAMES: dict[int, Any] = {
    Tier.MANUAL: _("Manual"),
    Tier.BASELINE: _("Baseline"),
    Tier.CALIBRATED: _("Calibrated"),
    Tier.SEASONAL: _("Seasonal"),
}

TIER_STATUS_NAMES: dict[str, Any] = {
    TierStatus.INSUFFICIENT_DATA: _("Insufficient data"),
    TierStatus.STALE: _("Stale data"),
    TierStatus.INCONSISTENT_STOCK: _("Contradicting stock records"),
    TierStatus.OK: _("OK"),
}

# What is missing, as a heading for a number of items.
NEED_LABELS: dict[str, Any] = {
    NeedCode.SUPPLIER_LEAD_TIME: _("Supplier lead time"),
    NeedCode.USABLE_HISTORY_DAYS: _("Sales history without stockout weeks"),
    NeedCode.WEEKS_WITH_SALES: _("Weeks with sales"),
    NeedCode.HISTORY_WEEKS: _("Longer sales history"),
    NeedCode.VERIFIED_STOCK_WEEKS: _("Weeks with known stock"),
    NeedCode.PURCHASE_HISTORY_DAYS: _("Purchase history"),
    NeedCode.CONSISTENT_STOCK: _("Stock records without contradictions"),
    NeedCode.RECENT_DATA: _("Recent sales or stock records"),
}

# What one item needs. "x of y" avoids plurals, which differ between languages.
NEED_MESSAGES: dict[str, Any] = {
    NeedCode.SUPPLIER_LEAD_TIME: _("Add an active supplier part with its lead time."),
    NeedCode.USABLE_HISTORY_DAYS: _(
        "Sales history, not counting stockout weeks: %(have)s of %(required)s days."
    ),
    NeedCode.WEEKS_WITH_SALES: _(
        "Weeks with sales, not counting stockout weeks: %(have)s of %(required)s."
    ),
    NeedCode.HISTORY_WEEKS: _(
        "Weeks from the first sale to the latest sale or stock record: %(have)s of %(required)s."
    ),
    NeedCode.VERIFIED_STOCK_WEEKS: _(
        "Weeks with known stock, from stock counts: %(have)s of %(required)s."
    ),
    NeedCode.PURCHASE_HISTORY_DAYS: _(
        "Days since the oldest order that has been received: %(have)s of %(required)s."
    ),
    NeedCode.CONSISTENT_STOCK: _("Correct the stock records that contradict each other."),
    NeedCode.RECENT_DATA: _("Add recent sales or stock records. The latest ones are too old."),
}


def missing_sales_message(weeks: Sequence[date]) -> str:
    """The warning for `ForecastRun.missing_sales_weeks`, when there are any."""
    return str(MISSING_SALES) % {
        "first": formats.date_format(weeks[0]),
        "last": formats.date_format(weeks[-1] + timedelta(days=6)),
        "weeks": len(weeks),
    }


def need_message(need: dict[str, Any]) -> str:
    """The sentence for one entry of `Forecast.tier_needs`."""
    return str(NEED_MESSAGES[need["code"]]) % need
