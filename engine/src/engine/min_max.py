"""The manual rule of a tier 0 item: a minimum and a maximum that a buyer sets (FR-C5, FR-D1).

Pure Python, no Django. An item at tier 0 has too little data for a forecast, so the reorder policy
(`engine.policy`) cannot plan it. A buyer can give it a minimum and a maximum stock instead. Nothing
in this plan is estimated: it compares the stock with two numbers that a person chose.

The rule
--------
    position = stock on hand + stock on order
    shortage = maximum - position if the position is below the minimum, else 0
    quantity = 0 if there is no shortage, else the fewest whole packs that cover both the shortage
               and the minimum order quantity

Packs and the minimum order round up, as in the reorder policy, so an order can end above the
maximum. `MinMaxNumbers.above_maximum` says by how much; show it, because the buyer set that limit.

Status (rule 3: loud failure)
-----------------------------
Every plan has a reason, which gives its status, and says that it is a MANUAL_RULE. An item without
a rule stays INSUFFICIENT_DATA. So does one whose stock is not known, or is older than the age at
which the tier gate calls data stale. Those have no numbers at all: None, never zero.

A rule is only for tier 0. From tier 1 the forecast decides, and asking for a manual plan there
raises ValueError.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from enum import StrEnum

from engine.policy import PRECISION, PolicyStatus, check_quantity, packs_to_order
from engine.tiers import DEFAULT_TIER_CONFIG, Tier

# Stored with every plan. Change it with every change that can alter a number; never reuse one.
FORMULA_VERSION = "min-max-1"
MANUAL_RULE = "MANUAL_RULE"

_ZERO = Decimal(0)


class MinMaxReason(StrEnum):
    """The names shared with `engine.policy.PolicyReason` mean the same."""

    BELOW_MINIMUM = "BELOW_MINIMUM"
    ENOUGH_STOCK = "ENOUGH_STOCK"
    NO_RULE = "NO_RULE"  # nobody set a minimum and a maximum
    STOCK_UNKNOWN = "STOCK_UNKNOWN"
    STOCK_OUTDATED = "STOCK_OUTDATED"  # older than `max_stock_age_days`


_STATUS = {
    MinMaxReason.BELOW_MINIMUM: PolicyStatus.ORDER,
    MinMaxReason.ENOUGH_STOCK: PolicyStatus.NO_ORDER,
    MinMaxReason.NO_RULE: PolicyStatus.INSUFFICIENT_DATA,
    MinMaxReason.STOCK_UNKNOWN: PolicyStatus.INSUFFICIENT_DATA,
    MinMaxReason.STOCK_OUTDATED: PolicyStatus.INSUFFICIENT_DATA,
}


@dataclass(frozen=True)
class MinMaxRule:
    """In stock units. The two can be equal: then every order fills up to that level."""

    minimum: Decimal  # above zero: the position is never below zero, so 0 would never order
    maximum: Decimal

    def __post_init__(self) -> None:
        check_quantity("minimum", self.minimum, above_zero=True)
        check_quantity("maximum", self.maximum, above_zero=True)
        if self.maximum < self.minimum:
            raise ValueError("maximum must not be below minimum")


@dataclass(frozen=True)
class MinMaxInputs:
    """Everything besides the rule that decides the order. Quantities are in stock units."""

    moq: Decimal
    pack_size: Decimal  # stock units per pack
    on_hand: Decimal | None  # None: not known
    stock_date: date | None  # the last day whose sales and deliveries are in on_hand
    on_order: Decimal  # ordered and not received yet
    as_of: date  # the data cutoff of the run
    max_stock_age_days: int = DEFAULT_TIER_CONFIG.stale_after_days

    def __post_init__(self) -> None:
        check_quantity("moq", self.moq, above_zero=True)
        check_quantity("pack_size", self.pack_size, above_zero=True)
        check_quantity("on_order", self.on_order)
        if (self.on_hand is None) != (self.stock_date is None):
            raise ValueError("on_hand and stock_date must be given together")
        if self.on_hand is not None:
            check_quantity("on_hand", self.on_hand)
        if self.max_stock_age_days < 0:
            raise ValueError("max_stock_age_days must not be negative")


@dataclass(frozen=True)
class MinMaxNumbers:
    position: Decimal
    shortage: Decimal  # up to the maximum; zero if the position is not below the minimum
    packs: int
    quantity: Decimal  # packs * pack_size
    above_maximum: Decimal  # what whole packs or the minimum order bring over the maximum


@dataclass(frozen=True)
class MinMaxPlan:
    """The outcome for one item. `numbers` is None unless the status is ORDER or NO_ORDER."""

    reason: MinMaxReason
    rule: MinMaxRule | None
    inputs: MinMaxInputs
    numbers: MinMaxNumbers | None = None
    formula_version: str = FORMULA_VERSION
    basis: str = MANUAL_RULE  # the label that tells this plan from one made from a forecast

    @property
    def status(self) -> PolicyStatus:
        return _STATUS[self.reason]


def plan_min_max(tier: Tier, rule: MinMaxRule | None, inputs: MinMaxInputs) -> MinMaxPlan:
    """What to order now for one item at tier 0. `rule` is None if the buyer has not set one."""
    if tier is not Tier.MANUAL:
        raise ValueError(f"a manual rule is only for tier 0, not for tier {tier}")
    if rule is None:
        return MinMaxPlan(MinMaxReason.NO_RULE, None, inputs)
    if inputs.on_hand is None or inputs.stock_date is None:
        return MinMaxPlan(MinMaxReason.STOCK_UNKNOWN, rule, inputs)
    if (inputs.as_of - inputs.stock_date).days > inputs.max_stock_age_days:
        return MinMaxPlan(MinMaxReason.STOCK_OUTDATED, rule, inputs)

    with localcontext(prec=PRECISION):
        position = inputs.on_hand + inputs.on_order
        below = position < rule.minimum
        shortage = rule.maximum - position if below else _ZERO
        packs = packs_to_order(shortage, inputs.moq, inputs.pack_size)
        quantity = packs * inputs.pack_size
        numbers = MinMaxNumbers(
            position=position,
            shortage=shortage,
            packs=packs,
            quantity=quantity,
            above_maximum=max(_ZERO, position + quantity - rule.maximum) if below else _ZERO,
        )
    reason = MinMaxReason.BELOW_MINIMUM if below else MinMaxReason.ENOUGH_STOCK
    return MinMaxPlan(reason, rule, inputs, numbers)
