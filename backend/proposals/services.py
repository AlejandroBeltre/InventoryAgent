"""Turn the current forecasts into proposals: one draft purchase order per supplier (FR-D4).

`generate` does everything in one transaction, inside the request: either every active item has its
plan, every order its line and every proposal its risk checks, or nothing was written. There is no
other way to create a proposal, and nothing here can approve one.

New proposals replace the earlier ones that nobody approved: those are cancelled in the same
transaction (owner decision 2026-12-28). Approved ones stay, and count as stock on order.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from alerts.models import Code
from alerts.services import raise_alert
from audit.context import correlation_scope
from audit.services import record_event
from catalog.models import Item, Supplier, SupplierPart
from catalog.services import lock_active_rows
from django.db import transaction
from django.utils import timezone
from forecasts.models import Forecast, ForecastRun
from forecasts.runs import latest_completed_run
from history.services import get_default_location
from policies.services import load_policies
from tenants.context import get_current_tenant
from tenants.models import Tenant

from engine.policy import PolicyStatus
from engine.weekly import first_open_week, week_start

from .expiry import expires_at_of_new
from .explanations import explain
from .models import ItemPlan, Proposal, ProposalLine, ProposalRun, State
from .planning import ItemFacts, plan_item
from .positions import read_positions
from .risk import check_proposals
from .states import change_state, lock_proposed

BATCH = 500  # rows per query, insert and audit event of plans
LINES_PER_EVENT = 100  # their values fit in one audit event


class NoForecastRun(Exception):
    """The tenant has no completed forecast run."""


class ForecastRunOutdated(Exception):
    """The forecast run is from an earlier week, so its first weeks are over."""


class AlreadyGenerated(Exception):
    """The forecast run already has its proposals."""


def generate(user: Any) -> ProposalRun:
    """Plan every active item from the current forecast run and propose what to order.

    Raises NoForecastRun, ForecastRunOutdated, AlreadyGenerated, DefaultLocationMissing, or
    catalog.services.InactiveReference when a supplier, part or item was deactivated meanwhile.
    """
    with transaction.atomic():
        # Requests of one tenant take turns, so that two cannot both generate (accounts/locking).
        tenant = Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)
        now = timezone.now()
        today = now.date()
        forecast_run = _usable_forecast_run(today)
        # Before the stock is read: a proposal that changes its state meanwhile could be neither on
        # order nor cancelled.
        replaced = lock_proposed()
        plans = list(_plans(forecast_run, today))
        orders = [plan for plan in plans if plan.status == PolicyStatus.ORDER]
        _lock(plans, orders)

        statuses = Counter(plan.status for plan in plans)
        run: ProposalRun = ProposalRun.objects.create(
            forecast_run=forecast_run,
            as_of=today,
            total_items=len(plans),
            order_items=statuses[PolicyStatus.ORDER],
            no_order_items=statuses[PolicyStatus.NO_ORDER],
            insufficient_items=statuses[PolicyStatus.INSUFFICIENT_DATA],
            failed_items=statuses[PolicyStatus.FAILED],
            created_by=user,
        )
        with correlation_scope(f"proposal-run-{run.pk}"):
            for proposal_id in replaced:
                change_state(proposal_id, State.CANCELLED, actor=user, replaced_by=run)
            _save_plans(run, plans, user)
            proposals = _save_proposals(
                run, orders, tenant.currency_code, expires_at_of_new(now), user
            )
            check_proposals(run, user)
            record_event(
                event_type="proposal_run.completed",
                actor=user,
                target=run,
                payload={
                    "forecast_run": forecast_run.pk,
                    "as_of": today,
                    "proposals": proposals,
                    "cancelled": len(replaced),
                    "reasons": dict(Counter(str(plan.reason) for plan in plans)),
                },
            )
            if run.failed_items:
                raise_alert(
                    Code.PROPOSAL_RUN_PARTIAL,
                    run=run.pk,
                    failed=run.failed_items,
                    total=run.total_items,
                )
    return run


def _usable_forecast_run(today: date) -> ForecastRun:
    run = latest_completed_run()
    if run is None:
        raise NoForecastRun
    if ProposalRun.objects.filter(forecast_run=run).exists():
        raise AlreadyGenerated
    if first_open_week(run.data_cutoff) != week_start(today):
        raise ForecastRunOutdated
    return run


def _plans(run: ForecastRun, today: date) -> Iterator[ItemPlan]:
    location = get_default_location()
    policies = load_policies()
    items = list(Item.objects.filter(is_active=True).order_by("pk"))
    for start in range(0, len(items), BATCH):
        batch = items[start : start + BATCH]
        ids = [item.pk for item in batch]
        # `inputs` is the whole weekly series, which the policy does not need.
        forecasts = {
            forecast.item_id: forecast
            for forecast in Forecast.objects.filter(
                run=run, item_id__in=ids, location=location
            ).defer("inputs")
        }
        parts: defaultdict[int, list[SupplierPart]] = defaultdict(list)
        for part in SupplierPart.objects.filter(
            item_id__in=ids, is_active=True, supplier__is_active=True
        ):
            parts[part.item_id].append(part)
        positions = read_positions(ids, location_id=location.pk, as_of=today)
        for item in batch:
            yield plan_item(
                ItemFacts(
                    item=item,
                    forecast=forecasts.get(item.pk),
                    parts=parts[item.pk],
                    position=positions[item.pk],
                    policy=policies.for_category(item.category_id),
                    as_of=today,
                )
            )


def _lock(plans: Sequence[ItemPlan], orders: Sequence[ItemPlan]) -> None:
    """Hold what the orders name, so that it stays active until they are saved.

    The parts of every plan, not only of the orders: a plan row key-shares its part later, and
    asking for a part after holding its item could deadlock with an update of the part.
    """
    lock_active_rows(SupplierPart, {p.supplier_part_id for p in plans if p.supplier_part_id})
    lock_active_rows(Item, {plan.item_id for plan in orders})
    lock_active_rows(Supplier, {plan.inputs["supplier"] for plan in orders})


def _save_plans(run: ProposalRun, plans: Sequence[ItemPlan], user: Any) -> None:
    for start in range(0, len(plans), BATCH):
        batch = plans[start : start + BATCH]
        for plan in batch:
            plan.run = run
        saved = ItemPlan.objects.bulk_create(batch)
        record_event(
            event_type="item_plan.created",
            actor=user,
            payload={
                "count": len(saved),
                "statuses": dict(Counter(plan.status for plan in saved)),
                "ids": [plan.pk for plan in saved],
            },
        )


def _save_proposals(
    run: ProposalRun,
    orders: Sequence[ItemPlan],
    currency_code: str | None,
    expires_at: datetime,
    user: Any,
) -> int:
    by_supplier: defaultdict[int, list[ItemPlan]] = defaultdict(list)
    for plan in orders:
        by_supplier[plan.inputs["supplier"]].append(plan)
    suppliers = Supplier.objects.in_bulk(by_supplier)
    for supplier_id, plans in sorted(by_supplier.items()):
        proposal: Proposal = Proposal.objects.create(
            run=run,
            supplier_id=supplier_id,
            supplier_name=suppliers[supplier_id].name,
            currency_code=currency_code,
            expires_at=expires_at,
            created_by=user,
        )
        lines = ProposalLine.objects.bulk_create(_line(proposal, plan) for plan in plans)
        record_event(
            event_type="proposal.created",
            actor=user,
            target=proposal,
            payload={
                "run": run.pk,
                "supplier": supplier_id,
                "lines": len(lines),
                "total": sum((line.amount for line in lines), Decimal(0)),
                "currency_code": currency_code,
                "expires_at": expires_at,
            },
        )
        for start in range(0, len(lines), LINES_PER_EVENT):
            record_event(
                event_type="proposal_line.created",
                actor=user,
                target=proposal,
                payload={
                    "lines": [
                        {
                            "id": line.pk,
                            "item": line.item_id,
                            "quantity": line.quantity,
                            "unit_cost": line.unit_cost,
                        }
                        for line in lines[start : start + LINES_PER_EVENT]
                    ]
                },
            )
    return len(by_supplier)


def _line(proposal: Proposal, plan: ItemPlan) -> ProposalLine:
    return ProposalLine(
        proposal=proposal,
        plan=plan,
        item_id=plan.item_id,
        supplier_part_id=plan.supplier_part_id,
        item_sku=plan.item.sku,
        item_name=plan.item.name,
        # From the plan: the unit and the pack that the quantity was computed with.
        stock_unit=plan.inputs["stock_unit"],
        pack_size=Decimal(plan.inputs["pack_size"]),
        pack_unit=plan.inputs["pack_unit"],
        quantity=Decimal(plan.numbers["quantity"]),
        unit_cost=Decimal(plan.inputs["unit_cost"]),
        explanation=explain(plan.source, plan.inputs, plan.numbers),
    )
