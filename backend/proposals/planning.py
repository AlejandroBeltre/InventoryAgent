"""What to order of one item: from its stored forecast, stock and supplier to an `ItemPlan`.

An item at tier 0 has no forecast. If a buyer gave it a minimum and a maximum, `engine.min_max`
makes its plan, with the source `manual_rule`. Without that rule it stays INSUFFICIENT_DATA.

An item whose data stopped gets no plan either, whatever its tier. The tier gate says so: its status
is STALE when the last sale or stock record is more than `TierConfig.stale_after_days` before the
cutoff of the forecast run. The forecast counts the silent weeks as zero sales and the stock count
is old, so both would say that there is enough stock. New data needs a new forecast run. The manual
rule has the same limit of its own, and also accepts a count that is newer than the run.

The rule for all others is `engine.policy`. This module gives it its inputs, stops before it when
something is missing, and writes down everything that decided the outcome:

    inputs    stock_unit, service_level, review_period_days
              on_hand, count_date, stock_date, on_order, oldest_open_order
              tier, tier_status, last_data_date, model, low_confidence
                                                          null without a forecast
              supplier, lead_time_days, moq, pack_size, pack_unit, unit_cost, horizon_weeks
                                                          null without a supplier
    numbers   demand_from, demand_to, missing_sales_weeks, expected_demand, reorder_point,
              position, shortage, packs, quantity

A manual rule adds min_stock, max_stock and inconsistent_stock to the inputs. Its numbers
are position, shortage, packs, quantity and above_maximum.

`stock_date` is the last day whose sales are in `on_hand`. A forecast that starts in the past says
that the client has not sent the sales after that, so the stock cannot be newer unless it was
counted later.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from catalog.models import Item, SupplierPart
from catalog.quantities import QUANTITY_MAX
from forecasts import services as forecast_services
from forecasts.batches import log_failure
from forecasts.models import Forecast
from policies.services import Policy, min_max_rule

from engine.forecasting import ForecastStatus
from engine.min_max import FORMULA_VERSION as MIN_MAX_VERSION
from engine.min_max import MinMaxInputs, MinMaxPlan, MinMaxRule, plan_min_max
from engine.policy import (
    FORMULA_VERSION,
    OrderPlan,
    PolicyStatus,
    ReorderInputs,
    plan_order,
)
from engine.tiers import Tier, TierReason, TierStatus
from engine.weekly import PlanningHorizon, first_open_week

from .models import ItemPlan, Reason, Source
from .positions import StockPosition
from .sourcing import choose_part

logger = logging.getLogger(__name__)

_INSUFFICIENT = PolicyStatus.INSUFFICIENT_DATA
_FAILED = PolicyStatus.FAILED
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class ItemFacts:
    """Everything that decides the plan of one item, read from the database."""

    item: Item
    forecast: Forecast | None  # None: the item is not in the forecast run
    parts: Collection[SupplierPart]  # active ones of active suppliers
    position: StockPosition
    policy: Policy
    as_of: date


def plan_item(facts: ItemFacts) -> ItemPlan:
    """The plan of one item, not saved. An unexpected error fails this item only."""
    part = choose_part(facts.parts)
    # From tier 1 the forecast decides, and a rule that is still stored is not used.
    if facts.forecast is not None and facts.forecast.tier == Tier.MANUAL:
        rule = min_max_rule(facts.item)
        if rule is not None:
            return _manual_plan(facts, facts.forecast, part, rule)
    status, reason, numbers = _outcome(facts, part)
    return ItemPlan(
        item=facts.item,
        source=Source.FORECAST,
        status=status.value,
        reason=reason,
        formula_version=FORMULA_VERSION,
        forecast=facts.forecast,
        supplier_part=part,
        inputs=_inputs(facts, part),
        numbers=numbers,
    )


def _outcome(
    facts: ItemFacts, part: SupplierPart | None
) -> tuple[PolicyStatus, Reason, dict[str, Any]]:
    forecast, on_hand = facts.forecast, facts.position.on_hand
    if forecast is None:
        return _INSUFFICIENT, Reason.NOT_IN_RUN, {}
    if forecast.status == ForecastStatus.FAILED:
        return _FAILED, Reason.FORECAST_FAILED, {}
    if forecast.tier_status == TierStatus.STALE:
        return _INSUFFICIENT, Reason.DATA_OUTDATED, {}
    if forecast.status == ForecastStatus.INSUFFICIENT_DATA:
        return _INSUFFICIENT, Reason.NO_FORECAST, {}
    if part is None:
        return _INSUFFICIENT, Reason.NO_SUPPLIER, {}
    if on_hand is not None and on_hand < 0:
        return _INSUFFICIENT, Reason.NEGATIVE_STOCK, {}
    try:
        plan = plan_order(
            forecast_services.stored_result(forecast),
            ReorderInputs(
                horizon=_horizon(facts, part),
                service_level=facts.policy.service_level.value,
                moq=part.moq,
                pack_size=part.pack_size,
                on_hand=on_hand,
                stock_date=_stock_date(facts),
                on_order=facts.position.on_order,
            ),
        )
        numbers = _numbers(plan, forecast)
        if plan.numbers and plan.numbers.quantity > QUANTITY_MAX:
            raise OverflowError("the quantity does not fit in an order")
    except Exception as exc:
        log_failure(logger, f"plan of item {facts.item.pk}", exc)
        return _FAILED, Reason.CALCULATION_FAILED, {}
    return plan.status, Reason(plan.reason.value), numbers


def _manual_plan(
    facts: ItemFacts, forecast: Forecast, part: SupplierPart | None, rule: MinMaxRule
) -> ItemPlan:
    status, reason, numbers = _manual_outcome(facts, forecast, part, rule)
    return ItemPlan(
        item=facts.item,
        source=Source.MANUAL_RULE,
        status=status.value,
        reason=reason,
        formula_version=MIN_MAX_VERSION,
        forecast=forecast,  # its row says that the item is at tier 0, and why
        supplier_part=part,
        inputs={
            **_inputs(facts, part),
            "min_stock": _text(rule.minimum),
            "max_stock": _text(rule.maximum),
            # `tier_status` hides this behind INSUFFICIENT_DATA.
            "inconsistent_stock": TierReason.INCONSISTENT_STOCK in forecast.tier_reasons,
        },
        numbers=numbers,
    )


def _manual_outcome(
    facts: ItemFacts, forecast: Forecast, part: SupplierPart | None, rule: MinMaxRule
) -> tuple[PolicyStatus, Reason, dict[str, Any]]:
    position = facts.position
    if part is None:
        return _INSUFFICIENT, Reason.NO_SUPPLIER, {}
    if position.on_hand is not None and position.on_hand < 0:
        return _INSUFFICIENT, Reason.NEGATIVE_STOCK, {}
    try:
        plan = plan_min_max(
            Tier.MANUAL,
            rule,
            MinMaxInputs(
                moq=part.moq,
                pack_size=part.pack_size,
                on_hand=position.on_hand,
                # The last record of the item: a sale or a count. The tier gate calls data stale by
                # the same date. A count can be newer than the forecast run.
                stock_date=position.count_date
                and max(position.count_date, forecast.last_data_date or position.count_date),
                on_order=position.on_order,
                as_of=forecast.data_cutoff,
            ),
        )
        if plan.numbers and plan.numbers.quantity > QUANTITY_MAX:
            raise OverflowError("the quantity does not fit in an order")
    except Exception as exc:
        log_failure(logger, f"manual plan of item {facts.item.pk}", exc)
        return _FAILED, Reason.CALCULATION_FAILED, {}
    return plan.status, Reason(plan.reason.value), _manual_numbers(plan)


def _manual_numbers(plan: MinMaxPlan) -> dict[str, Any]:
    numbers = plan.numbers
    if numbers is None:
        return {}
    return {
        "position": _text(numbers.position),
        "shortage": _text(numbers.shortage),
        "packs": numbers.packs,
        "quantity": _text(numbers.quantity),
        "above_maximum": _text(numbers.above_maximum),
    }


def _horizon(facts: ItemFacts, part: SupplierPart) -> PlanningHorizon:
    return PlanningHorizon(part.lead_time_days, facts.policy.review_period_days.value)


def _stock_date(facts: ItemFacts) -> date | None:
    counted = facts.position.count_date
    if counted is None:
        return None
    forecast = facts.forecast
    if forecast is None or not forecast.periods:
        return facts.as_of
    start = date.fromisoformat(forecast.periods[0]["week_start"])
    if start >= _planning_start(forecast):
        return facts.as_of
    return max(counted, start - _DAY)


def _planning_start(forecast: Forecast) -> date:
    """The Monday of the first week to plan for. Earlier weeks of a forecast lack their sales."""
    return first_open_week(forecast.data_cutoff)


def _inputs(facts: ItemFacts, part: SupplierPart | None) -> dict[str, Any]:
    forecast, position = facts.forecast, facts.position
    return {
        "stock_unit": facts.item.stock_unit,
        "service_level": str(facts.policy.service_level.value),
        "review_period_days": facts.policy.review_period_days.value,
        "on_hand": _text(position.on_hand),
        "count_date": _iso(position.count_date),
        "stock_date": _iso(_stock_date(facts)),
        "on_order": _text(position.on_order),
        "oldest_open_order": _iso(position.oldest_open_order),
        # A purchase order that nobody places or records holds back the next one (S5-08).
        "on_order_approved": _text(position.approved_open),
        "open_proposals": list(position.open_proposals),
        "tier": forecast and forecast.tier,
        "tier_status": forecast and forecast.tier_status,
        "last_data_date": _iso(forecast.last_data_date) if forecast else None,
        "model": forecast and forecast.model_name,
        "low_confidence": forecast and forecast.low_confidence,
        "supplier": part and part.supplier_id,
        "lead_time_days": part and part.lead_time_days,
        "moq": _text(part.moq if part else None),
        "pack_size": _text(part.pack_size if part else None),
        "pack_unit": part and part.pack_unit,
        "unit_cost": part and str(part.unit_cost),
        "horizon_weeks": part and _horizon(facts, part).weeks,
    }


def _numbers(plan: OrderPlan, forecast: Forecast) -> dict[str, Any]:
    numbers = plan.numbers
    if numbers is None:
        return {}
    start = _planning_start(forecast)
    return {
        "demand_from": numbers.demand_from.isoformat(),
        "demand_to": (start + timedelta(weeks=plan.inputs.horizon.weeks) - _DAY).isoformat(),
        "missing_sales_weeks": (start - numbers.demand_from).days // 7,
        "expected_demand": _text(numbers.demand.expected),
        "reorder_point": _text(numbers.reorder_point),
        "position": _text(numbers.position),
        "shortage": _text(numbers.shortage),
        "packs": numbers.packs,
        "quantity": _text(numbers.quantity),
    }


def _text(quantity: Decimal | None) -> str | None:
    return None if quantity is None else f"{quantity:.3f}"


def _iso(day: date | None) -> str | None:
    return None if day is None else day.isoformat()
