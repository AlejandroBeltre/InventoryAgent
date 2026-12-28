"""Risk checks of a proposed purchase order (FR-E1, FR-E2).

Pure Python, no Django. Each check is an independent function that takes the facts it needs and
returns one `Finding`: a reason, which gives its status and severity, and the numbers behind it.

    check_unit_price     one line: its unit cost against what was paid for the item before
    check_quantity_against_forecast
                         one line: the stock after the order against the need in the forecast
    check_new_supplier   the order: whether anything was ever bought from the supplier
    check_duplicate      one line: whether the item was already ordered in the last days
    check_split_order    the order: whether it and the other recent orders to its supplier pass a
                         limit together
    check_budget         the order: whether it takes the spending of the month over a cap

Status (rule 3: loud failure)
-----------------------------
A check that lacks its data says INSUFFICIENT_DATA; it never passes for that reason. Such a finding
has the severity MEDIUM, because the approver has to look at what the check could not. A check that
crashed is reported by the caller as `CHECK_FAILED`, with the severity HIGH: an order that nobody
could check is not treated as a safe one. Only a PASSED finding has no severity.

The limits are in `RiskThresholds`. A finding carries those it was compared with, so it can be read
later even if they have changed since.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from enum import StrEnum
from statistics import median

from engine.policy import PRECISION, check_quantity

# Stored with every finding. Change it with every change that can alter one; never reuse one.
RULES_VERSION = "risk-2"

Number = Decimal | int | date | None
# `check_budget` has a list: one entry for each cap that applies to the order.
Numbers = Mapping[str, Number | Sequence[Mapping[str, Number | str]]]


class RiskKind(StrEnum):
    UNIT_PRICE = "UNIT_PRICE"
    QUANTITY = "QUANTITY"
    NEW_SUPPLIER = "NEW_SUPPLIER"
    DUPLICATE = "DUPLICATE"
    SPLIT_ORDER = "SPLIT_ORDER"
    BUDGET_CAP = "BUDGET_CAP"


class RiskStatus(StrEnum):
    PASSED = "PASSED"
    FLAGGED = "FLAGGED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    FAILED = "FAILED"


class RiskSeverity(StrEnum):
    MEDIUM = "MEDIUM"  # the approver should look at it
    HIGH = "HIGH"  # the order needs the stricter approval (FR-E3)


class RiskReason(StrEnum):
    PRICE_IN_RANGE = "PRICE_IN_RANGE"
    PRICE_ABOVE_HISTORY = "PRICE_ABOVE_HISTORY"
    PRICE_BELOW_HISTORY = "PRICE_BELOW_HISTORY"
    PRICE_HISTORY_SHORT = "PRICE_HISTORY_SHORT"
    QUANTITY_IN_RANGE = "QUANTITY_IN_RANGE"
    QUANTITY_ABOVE_FORECAST = "QUANTITY_ABOVE_FORECAST"
    QUANTITY_BELOW_FORECAST = "QUANTITY_BELOW_FORECAST"
    NO_FORECAST = "NO_FORECAST"
    SUPPLIER_KNOWN = "SUPPLIER_KNOWN"
    SUPPLIER_NEW = "SUPPLIER_NEW"
    NO_PURCHASE_HISTORY = "NO_PURCHASE_HISTORY"
    NO_DUPLICATE = "NO_DUPLICATE"
    SAME_ORDER_AGAIN = "SAME_ORDER_AGAIN"
    ITEM_ORDERED_RECENTLY = "ITEM_ORDERED_RECENTLY"
    NO_OTHER_ORDERS = "NO_OTHER_ORDERS"
    ORDERS_WITHIN_LIMIT = "ORDERS_WITHIN_LIMIT"
    ORDERS_ABOVE_LIMIT = "ORDERS_ABOVE_LIMIT"
    ORDER_LIMIT_UNKNOWN = "ORDER_LIMIT_UNKNOWN"
    NO_BUDGET_CAP = "NO_BUDGET_CAP"
    WITHIN_BUDGET = "WITHIN_BUDGET"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    CHECK_FAILED = "CHECK_FAILED"


_NOT_FLAGGED = {
    RiskReason.PRICE_IN_RANGE: RiskStatus.PASSED,
    RiskReason.QUANTITY_IN_RANGE: RiskStatus.PASSED,
    RiskReason.SUPPLIER_KNOWN: RiskStatus.PASSED,
    RiskReason.NO_DUPLICATE: RiskStatus.PASSED,
    RiskReason.NO_OTHER_ORDERS: RiskStatus.PASSED,
    RiskReason.ORDERS_WITHIN_LIMIT: RiskStatus.PASSED,
    RiskReason.NO_BUDGET_CAP: RiskStatus.PASSED,
    RiskReason.WITHIN_BUDGET: RiskStatus.PASSED,
    RiskReason.PRICE_HISTORY_SHORT: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.NO_FORECAST: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.NO_PURCHASE_HISTORY: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.ORDER_LIMIT_UNKNOWN: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.CHECK_FAILED: RiskStatus.FAILED,
}
STATUS_OF_REASON = {reason: _NOT_FLAGGED.get(reason, RiskStatus.FLAGGED) for reason in RiskReason}


@dataclass(frozen=True)
class RiskThresholds:
    """The limits of one client. The values here are the defaults."""

    price_history_days: int = 365
    price_min_purchases: int = 3  # fewer cannot show that a price is normal
    price_above_medium: Decimal = Decimal(10)  # percent over the typical price
    price_above_high: Decimal = Decimal(25)
    price_below_medium: Decimal = Decimal(30)  # percent under it: often a wrong unit or pack
    # The stock after the order, as a multiple of the need in the forecast.
    quantity_medium: Decimal = Decimal("1.5")
    quantity_high: Decimal = Decimal(3)
    # Shorter than a weekly rhythm: the same order on the next Monday is not a duplicate.
    duplicate_days: int = 7
    duplicate_tolerance: Decimal = Decimal(10)  # percent between two quantities that count as equal
    # Also shorter than a week, so regular weekly orders do not add up.
    split_days: int = 7
    # Orders to one supplier may reach this together, in the currency of the client. There is no
    # default that fits every currency, so without one the check says that it does not know.
    split_amount: Decimal | None = None

    def __post_init__(self) -> None:
        counts = (self.price_history_days, self.price_min_purchases)
        if min(*counts, self.duplicate_days, self.split_days) < 1:
            raise ValueError("the days and the number of purchases must be at least 1")
        if not 0 <= self.price_above_medium <= self.price_above_high:
            raise ValueError("the price limits must not be negative, and medium not above high")
        if not 0 <= self.price_below_medium <= 100:
            raise ValueError("price_below_medium must be from 0 to 100")
        if not 1 <= self.quantity_medium <= self.quantity_high:
            raise ValueError("the quantity limits must be at least 1, and medium not above high")
        if not 0 <= self.duplicate_tolerance <= 100:
            raise ValueError("duplicate_tolerance must be from 0 to 100")
        if self.split_amount is not None and self.split_amount <= 0:
            raise ValueError("split_amount must be above zero")


DEFAULT_THRESHOLDS = RiskThresholds()


@dataclass(frozen=True)
class Finding:
    """The outcome of one check. `severity` is None only when it passed."""

    kind: RiskKind
    reason: RiskReason
    severity: RiskSeverity | None
    numbers: Numbers

    def __post_init__(self) -> None:
        if (self.severity is None) != (self.status is RiskStatus.PASSED):
            raise ValueError("every finding that did not pass needs a severity, and no other")

    @property
    def status(self) -> RiskStatus:
        return STATUS_OF_REASON[self.reason]


@dataclass(frozen=True)
class EarlierOrder:
    """Another order of the same item: a recorded purchase or a purchase order made here."""

    ordered_on: date  # of a pending one: the day it was approved
    quantity: Decimal
    same_supplier: bool
    pending: bool = False  # approved and not ordered yet, so it counts whatever its age


@dataclass(frozen=True)
class Budget:
    """One cap that applies to an order, and what counts towards it in the month."""

    cap: Decimal
    order: Decimal  # the part of this order that the cap covers
    committed: Decimal  # bought or approved in the month
    waiting: Decimal  # in other proposals that wait for a decision
    category: str | None = None  # None: the cap of the client, for everything

    @property
    def total(self) -> Decimal:
        return self.order + self.committed + self.waiting


def failed(kind: RiskKind) -> Finding:
    """For a check that raised an exception."""
    return Finding(kind, RiskReason.CHECK_FAILED, RiskSeverity.HIGH, {})


def check_unit_price(
    unit_cost: Decimal,
    past_costs: Collection[Decimal],
    limits: RiskThresholds = DEFAULT_THRESHOLDS,
) -> Finding:
    """`past_costs`: the unit cost of each purchase of the item in the last `price_history_days`,
    from any supplier, without the free ones.

    The typical price is their median, so one odd purchase does not move it. A price outside the
    limits is flagged even against a single purchase, but a few purchases do not prove it normal.
    """
    _check_price("unit_cost", unit_cost)
    for cost in past_costs:
        _check_price("a past cost", cost, above_zero=True)
    numbers: dict[str, Number] = {
        "unit_cost": unit_cost,
        "purchases": len(past_costs),
        "history_days": limits.price_history_days,
        "min_purchases": limits.price_min_purchases,
        "above_medium_percent": limits.price_above_medium,
        "above_high_percent": limits.price_above_high,
        "below_medium_percent": limits.price_below_medium,
        "typical_cost": None,
        "change_percent": None,
    }
    if not past_costs:
        return Finding(
            RiskKind.UNIT_PRICE, RiskReason.PRICE_HISTORY_SHORT, RiskSeverity.MEDIUM, numbers
        )
    with localcontext(prec=PRECISION):
        typical = median(past_costs)
        change = (unit_cost - typical) / typical * 100
        numbers["typical_cost"] = _rounded(typical, "0.0001")
        numbers["change_percent"] = _rounded(change, "0.1")
    severity: RiskSeverity | None = None
    if change > limits.price_above_medium:
        reason = RiskReason.PRICE_ABOVE_HISTORY
        high = change > limits.price_above_high
        severity = RiskSeverity.HIGH if high else RiskSeverity.MEDIUM
    elif -change > limits.price_below_medium:
        reason, severity = RiskReason.PRICE_BELOW_HISTORY, RiskSeverity.MEDIUM
    elif len(past_costs) < limits.price_min_purchases:
        reason, severity = RiskReason.PRICE_HISTORY_SHORT, RiskSeverity.MEDIUM
    else:
        reason = RiskReason.PRICE_IN_RANGE
    return Finding(RiskKind.UNIT_PRICE, reason, severity, numbers)


def check_quantity_against_forecast(
    quantity: Decimal,
    position: Decimal,
    needed: Decimal | None,
    limits: RiskThresholds = DEFAULT_THRESHOLDS,
) -> Finding:
    """`position`: in stock plus on order, without this order. `needed`: the demand at the service
    level over the horizon (the reorder point); None if the item has no forecast.

    The quantity alone says little, because the stock may cover a part of the need. So the stock
    after the order is compared with the need.
    """
    check_quantity("quantity", quantity, above_zero=True)
    check_quantity("position", position)
    numbers: dict[str, Number] = {
        "quantity": quantity,
        "position": position,
        "needed": needed,
        "stock_after": position + quantity,
        "times_needed": None,
        "medium_times": limits.quantity_medium,
        "high_times": limits.quantity_high,
    }
    if needed is None:
        return Finding(RiskKind.QUANTITY, RiskReason.NO_FORECAST, RiskSeverity.MEDIUM, numbers)
    check_quantity("needed", needed, above_zero=True)
    with localcontext(prec=PRECISION):
        times = (position + quantity) / needed
        numbers["times_needed"] = _rounded(times, "0.01")
    severity: RiskSeverity | None = None
    if times < 1:
        reason, severity = RiskReason.QUANTITY_BELOW_FORECAST, RiskSeverity.MEDIUM
    elif times > limits.quantity_medium:
        reason = RiskReason.QUANTITY_ABOVE_FORECAST
        high = times > limits.quantity_high
        severity = RiskSeverity.HIGH if high else RiskSeverity.MEDIUM
    else:
        reason = RiskReason.QUANTITY_IN_RANGE
    return Finding(RiskKind.QUANTITY, reason, severity, numbers)


def check_new_supplier(purchases: int, first_purchase: date | None, any_purchases: bool) -> Finding:
    """`purchases`: how many are recorded from this supplier. `any_purchases`: whether the client
    has one from any supplier. Without any, every supplier would look new, so nothing is known."""
    if purchases < 0 or (purchases > 0) != (first_purchase is not None):
        raise ValueError("purchases and first_purchase do not agree")
    if purchases and not any_purchases:
        raise ValueError("purchases and any_purchases do not agree")
    numbers: dict[str, Number] = {"purchases": purchases, "first_purchase": first_purchase}
    severity: RiskSeverity | None = None
    if purchases:
        reason = RiskReason.SUPPLIER_KNOWN
    elif any_purchases:
        reason, severity = RiskReason.SUPPLIER_NEW, RiskSeverity.HIGH
    else:
        reason, severity = RiskReason.NO_PURCHASE_HISTORY, RiskSeverity.MEDIUM
    return Finding(RiskKind.NEW_SUPPLIER, reason, severity, numbers)


def check_duplicate(
    quantity: Decimal,
    earlier: Collection[EarlierOrder],
    as_of: date,
    limits: RiskThresholds = DEFAULT_THRESHOLDS,
) -> Finding:
    """`earlier`: the other orders of the same item, from any supplier. Those that are
    `duplicate_days` old or older are left out here, unless they are still pending.

    HIGH if any of them is from the same supplier with about the same quantity. MEDIUM if the item
    was ordered in any other way. The numbers are those of the most similar order.
    """
    check_quantity("quantity", quantity, above_zero=True)
    after = as_of - timedelta(days=limits.duplicate_days)
    recent = [order for order in earlier if order.pending or order.ordered_on > after]
    numbers: dict[str, Number] = {
        "quantity": quantity,
        "days": limits.duplicate_days,
        "tolerance_percent": limits.duplicate_tolerance,
        "recent_orders": len(recent),
        "other_quantity": None,
        "other_date": None,
    }
    if not recent:
        return Finding(RiskKind.DUPLICATE, RiskReason.NO_DUPLICATE, None, numbers)

    def difference(order: EarlierOrder) -> Decimal:
        return abs(order.quantity - quantity)

    def same_order(order: EarlierOrder) -> bool:
        allowed = max(quantity, order.quantity) * limits.duplicate_tolerance / 100
        return order.same_supplier and difference(order) <= allowed

    # An order that counts as the same always comes first: the nearest quantity need not be one,
    # because the tolerance grows with the larger of the two.
    with localcontext(prec=PRECISION):
        closest = min(
            recent,
            key=lambda o: (
                not same_order(o),
                not o.same_supplier,
                difference(o),
                -o.ordered_on.toordinal(),
                o.quantity,  # so that the order of `earlier` never matters
            ),
        )
        same = same_order(closest)
    numbers["other_quantity"] = closest.quantity
    numbers["other_date"] = closest.ordered_on
    if same:
        return Finding(RiskKind.DUPLICATE, RiskReason.SAME_ORDER_AGAIN, RiskSeverity.HIGH, numbers)
    return Finding(
        RiskKind.DUPLICATE, RiskReason.ITEM_ORDERED_RECENTLY, RiskSeverity.MEDIUM, numbers
    )


def check_split_order(
    order_total: Decimal,
    others: Collection[Decimal],
    limits: RiskThresholds = DEFAULT_THRESHOLDS,
) -> Finding:
    """`others`: the total of each other order to the same supplier in the last `split_days`, and of
    each that is still open.

    HIGH if there is another order and all of them together are over `split_amount`, also when one
    alone is over it. So one more order, or a larger one, never makes the outcome better.
    """
    _check_price("order_total", order_total)
    for total in others:
        _check_price("another total", total)
    with localcontext(prec=PRECISION):
        together = sum(others, order_total)
    numbers: dict[str, Number] = {
        "days": limits.split_days,
        "limit": limits.split_amount,
        "order_total": order_total,
        "other_orders": len(others),
        "total": together,
    }
    severity: RiskSeverity | None = None
    if not others:
        reason = RiskReason.NO_OTHER_ORDERS
    elif limits.split_amount is None:
        reason, severity = RiskReason.ORDER_LIMIT_UNKNOWN, RiskSeverity.MEDIUM
    elif together > limits.split_amount:
        reason, severity = RiskReason.ORDERS_ABOVE_LIMIT, RiskSeverity.HIGH
    else:
        reason = RiskReason.ORDERS_WITHIN_LIMIT
    return Finding(RiskKind.SPLIT_ORDER, reason, severity, numbers)


def check_budget(month: date, budgets: Sequence[Budget]) -> Finding:
    """`month`: its first day. `budgets`: every cap that covers a part of the order.

    HIGH if any cap is exceeded. The orders that wait for a decision count too: otherwise each of
    several orders could pass alone although they exceed the cap together.
    """
    for budget in budgets:
        _check_price("cap", budget.cap, above_zero=True)
        for name in ("order", "committed", "waiting"):
            _check_price(name, getattr(budget, name))
    with localcontext(prec=PRECISION):
        numbers: Numbers = {
            "month": month,
            "budgets": [
                {
                    "category": budget.category,
                    "cap": budget.cap,
                    "order": budget.order,
                    "committed": budget.committed,
                    "waiting": budget.waiting,
                    "total": budget.total,
                }
                for budget in budgets
            ],
        }
        exceeded = any(budget.total > budget.cap for budget in budgets)
    if exceeded:
        return Finding(RiskKind.BUDGET_CAP, RiskReason.BUDGET_EXCEEDED, RiskSeverity.HIGH, numbers)
    reason = RiskReason.WITHIN_BUDGET if budgets else RiskReason.NO_BUDGET_CAP
    return Finding(RiskKind.BUDGET_CAP, reason, None, numbers)


def _check_price(name: str, value: Decimal, *, above_zero: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if value < 0 or (above_zero and value == 0):
        raise ValueError(f"{name} must {'be above zero' if above_zero else 'not be negative'}")


def _rounded(value: Decimal, step: str) -> Decimal:
    return value.quantize(Decimal(step), ROUND_HALF_UP)
