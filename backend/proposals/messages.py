"""Why an item has its plan, and what a risk check found, in the reader's language.

Every reason needs a text.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from django.utils.translation import gettext_lazy as _

from engine.risk import RiskReason

from .formats import date_text, number_text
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


RISK_MESSAGES: dict[str, Any] = {
    RiskReason.PRICE_IN_RANGE: _(
        "The unit cost of %(unit_cost)s is close to the typical %(typical_cost)s "
        "(purchases in the last %(history_days)s days: %(purchases)s)."
    ),
    RiskReason.PRICE_ABOVE_HISTORY: _(
        "The unit cost of %(unit_cost)s is %(change_size)s%% above the typical %(typical_cost)s "
        "(purchases in the last %(history_days)s days: %(purchases)s)."
    ),
    RiskReason.PRICE_BELOW_HISTORY: _(
        "The unit cost of %(unit_cost)s is %(change_size)s%% below the typical %(typical_cost)s "
        "(purchases in the last %(history_days)s days: %(purchases)s). Check the unit and the "
        "pack size."
    ),
    RiskReason.PRICE_HISTORY_SHORT: _(
        "The unit cost of %(unit_cost)s could not be checked: there are too few purchases of this "
        "item in the last %(history_days)s days (found: %(purchases)s, needed: "
        "%(min_purchases)s)."
    ),
    RiskReason.QUANTITY_IN_RANGE: _(
        "With this order of %(quantity)s the stock is %(stock_after)s. The forecast needs "
        "%(needed)s."
    ),
    RiskReason.QUANTITY_ABOVE_FORECAST: _(
        "With this order of %(quantity)s the stock is %(stock_after)s, which is %(times_needed)s "
        "times the %(needed)s that the forecast needs."
    ),
    RiskReason.QUANTITY_BELOW_FORECAST: _(
        "With this order of %(quantity)s the stock is %(stock_after)s, which is less than the "
        "%(needed)s that the forecast needs."
    ),
    RiskReason.NO_FORECAST: _(
        "The quantity of %(quantity)s could not be checked: this item has no forecast."
    ),
    RiskReason.SUPPLIER_KNOWN: _(
        "This supplier has earlier purchases (%(purchases)s, the first on %(first_purchase)s)."
    ),
    RiskReason.SUPPLIER_NEW: _(
        "This is the first order to this supplier: it has no recorded purchases."
    ),
    RiskReason.NO_PURCHASE_HISTORY: _(
        "It could not be checked whether this supplier is new: no purchase from any supplier "
        "is recorded."
    ),
    RiskReason.NO_DUPLICATE: _("This item has no other order in the last %(days)s days."),
    RiskReason.SAME_ORDER_AGAIN: _(
        "Possible duplicate: this item was already ordered from the same supplier, or "
        "approved for it, on %(other_date)s, with a quantity of %(other_quantity)s. This order "
        "has %(quantity)s."
    ),
    RiskReason.ITEM_ORDERED_RECENTLY: _(
        "This item was already ordered or approved on %(other_date)s, with another quantity or "
        "from another supplier (%(other_quantity)s). This order has %(quantity)s."
    ),
    RiskReason.NO_OTHER_ORDERS: _(
        "This supplier has no other order in the last %(days)s days and none that is still open."
    ),
    RiskReason.ORDERS_WITHIN_LIMIT: _(
        "Other recent or open orders to this supplier: %(other_orders)s. Together with this one "
        "they come to %(total)s, within the limit of %(limit)s for %(days)s days."
    ),
    RiskReason.ORDERS_ABOVE_LIMIT: _(
        "Possible split order: other recent or open orders to this supplier: %(other_orders)s. "
        "Together with this one of %(order_total)s they come to %(total)s, above the limit of "
        "%(limit)s for %(days)s days."
    ),
    RiskReason.ORDER_LIMIT_UNKNOWN: _(
        "It could not be checked whether this order was split: there is no limit for the orders to "
        "one supplier. Together they come to %(total)s. Set the limit or the currency of the "
        "organisation."
    ),
    RiskReason.NO_BUDGET_CAP: _("No budget cap is set for this order."),
    RiskReason.WITHIN_BUDGET: _(
        "This order is within the monthly budget (%(budgets)s). The amounts include the other "
        "orders that wait for a decision."
    ),
    RiskReason.BUDGET_EXCEEDED: _(
        "This order exceeds the monthly budget (%(budgets)s). The amounts include the other orders "
        "that wait for a decision."
    ),
    RiskReason.CHECK_FAILED: _("This check failed with an error. Check it by hand."),
}
_DATES = ("first_purchase", "other_date", "month")
_BUDGET_OF_ALL = _("whole organisation: %(total)s of %(cap)s")
_BUDGET_OF_CATEGORY = _("category %(category)s: %(total)s of %(cap)s")


def risk_message(reason: str, numbers: Mapping[str, Any]) -> str:
    values = {
        name: date_text(value) if name in _DATES else number_text(value)
        for name, value in numbers.items()
        if value is not None and name != "budgets"
    }
    values["budgets"] = "; ".join(
        _budget_text(budget)
        for budget in numbers.get("budgets", ())
        # Of a flagged order, only the caps that it exceeds.
        if reason != RiskReason.BUDGET_EXCEEDED or Decimal(budget["total"]) > Decimal(budget["cap"])
    )
    # The text says "above" or "below" itself.
    values["change_size"] = values.get("change_percent", "").lstrip("-")
    return str(RISK_MESSAGES[reason]) % values


def _budget_text(budget: Mapping[str, Any]) -> str:
    text = _BUDGET_OF_ALL if budget["category"] is None else _BUDGET_OF_CATEGORY
    amounts = {name: number_text(budget[name]) for name in ("total", "cap")}
    return str(text) % {"category": budget["category"], **amounts}
