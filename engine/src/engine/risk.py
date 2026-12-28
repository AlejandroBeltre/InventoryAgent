"""Risk checks of a proposed purchase order (FR-E1, FR-E2).

Pure Python, no Django. Each check is an independent function that takes the facts it needs and
returns one `Finding`: a reason, which gives its status and severity, and the numbers behind it.

    check_unit_price     one line: its unit cost against what was paid for the item before
    check_quantity_against_forecast
                         one line: the stock after the order against the need in the forecast
    check_new_supplier   the order: whether anything was ever bought from the supplier
    check_duplicate      one line: whether the item was already ordered in the last days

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

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from enum import StrEnum
from statistics import median

from engine.policy import PRECISION, check_quantity

# Stored with every finding. Change it with every change that can alter one; never reuse one.
RULES_VERSION = "risk-1"

Number = Decimal | int | date | None


class RiskKind(StrEnum):
    UNIT_PRICE = "UNIT_PRICE"
    QUANTITY = "QUANTITY"
    NEW_SUPPLIER = "NEW_SUPPLIER"
    DUPLICATE = "DUPLICATE"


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
    CHECK_FAILED = "CHECK_FAILED"


_NOT_FLAGGED = {
    RiskReason.PRICE_IN_RANGE: RiskStatus.PASSED,
    RiskReason.QUANTITY_IN_RANGE: RiskStatus.PASSED,
    RiskReason.SUPPLIER_KNOWN: RiskStatus.PASSED,
    RiskReason.NO_DUPLICATE: RiskStatus.PASSED,
    RiskReason.PRICE_HISTORY_SHORT: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.NO_FORECAST: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.NO_PURCHASE_HISTORY: RiskStatus.INSUFFICIENT_DATA,
    RiskReason.CHECK_FAILED: RiskStatus.FAILED,
}
STATUS_OF_REASON = {reason: _NOT_FLAGGED.get(reason, RiskStatus.FLAGGED) for reason in RiskReason}


@dataclass(frozen=True)
class RiskThresholds:
    """Defaults, until each client can set its own (S5-06)."""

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

    def __post_init__(self) -> None:
        if min(self.price_history_days, self.price_min_purchases, self.duplicate_days) < 1:
            raise ValueError("the days and the number of purchases must be at least 1")
        if not 0 <= self.price_above_medium <= self.price_above_high:
            raise ValueError("the price limits must not be negative, and medium not above high")
        if not 0 <= self.price_below_medium <= 100:
            raise ValueError("price_below_medium must be from 0 to 100")
        if not 1 <= self.quantity_medium <= self.quantity_high:
            raise ValueError("the quantity limits must be at least 1, and medium not above high")
        if not 0 <= self.duplicate_tolerance <= 100:
            raise ValueError("duplicate_tolerance must be from 0 to 100")


DEFAULT_THRESHOLDS = RiskThresholds()


@dataclass(frozen=True)
class Finding:
    """The outcome of one check. `severity` is None only when it passed."""

    kind: RiskKind
    reason: RiskReason
    severity: RiskSeverity | None
    numbers: Mapping[str, Number]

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


def _check_price(name: str, value: Decimal, *, above_zero: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if value < 0 or (above_zero and value == 0):
        raise ValueError(f"{name} must {'be above zero' if above_zero else 'not be negative'}")


def _rounded(value: Decimal, step: str) -> Decimal:
    return value.quantize(Decimal(step), ROUND_HALF_UP)
