"""Why an item has its plan, in the reader's language. Every reason needs a text."""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _

from .models import ItemPlan, Reason, Source

REASON_MESSAGES: dict[str, Any] = {
    Reason.BELOW_REORDER_POINT: _(
        "The stock and the open orders do not cover the demand until the next order arrives."
    ),
    Reason.ENOUGH_STOCK: _(
        "The stock and the open orders cover the demand until the next order arrives."
    ),
    Reason.NO_DEMAND_EXPECTED: _(
        "The forecast expects no demand. This is less reliable for items that sell only a few "
        "times a year, so check their stock yourself."
    ),
    Reason.NO_FORECAST: _("There is not enough data to forecast this item."),
    Reason.FORECAST_TOO_SHORT: _(
        "The forecast is too short for the lead time and the review period. Run the forecast again."
    ),
    Reason.STOCK_UNKNOWN: _("The stock of this item was never counted. Add a stock count."),
    Reason.STOCK_OUTDATED: _(
        "The stock count is older than the sales history. Add a new stock count."
    ),
    Reason.DATA_OUTDATED: _(
        "There was no sale and no stock record of this item for too long, so it gets no order "
        "plan. Import its latest sales or add a stock count, then run the forecast again."
    ),
    Reason.FORECAST_FAILED: _("The forecast of this item failed with an error."),
    Reason.NOT_IN_RUN: _(
        "This item was added or activated after the forecast. Run the forecast again."
    ),
    Reason.NO_SUPPLIER: _("No active supplier sells this item. Add a supplier part."),
    Reason.NEGATIVE_STOCK: _(
        "The movements since the last stock count take out more than there was. Add a new stock "
        "count or correct the movements."
    ),
    Reason.BELOW_MINIMUM: _(
        "The stock and the open orders are below the minimum set for this item."
    ),
    Reason.CALCULATION_FAILED: _("The order quantity could not be calculated."),
}

# Where the reason means something else when a manual rule made the plan.
_MANUAL_RULE_MESSAGES: dict[str, Any] = {
    Reason.ENOUGH_STOCK: _("The stock and the open orders reach the minimum set for this item."),
    Reason.STOCK_OUTDATED: _(
        "There was no sale and no stock record of this item for too long. Add a new stock count."
    ),
}


def reason_message(plan: ItemPlan) -> str:
    message = REASON_MESSAGES[plan.reason]
    if plan.source == Source.MANUAL_RULE:
        message = _MANUAL_RULE_MESSAGES.get(plan.reason, message)
    return str(message)
