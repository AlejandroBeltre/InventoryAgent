"""The risk checks of the proposals (FR-E1): reads their facts, runs `engine.risk`, stores all.

`check_proposals` runs in the transaction that makes the proposals, so none exists without its
checks, and `check_edited_proposal` in the one that edits a proposal. The rules and their limits are
in `engine.risk`; this module only decides what they see:

* prices     purchases of the item, from any supplier, in the last `price_history_days`. Free ones
             are left out: they say nothing about the price.
* forecast   the reorder point and the stock position in the plan of the line. A manual rule has no
             forecast; a forecast plan without its reorder point is an error.
* supplier   every recorded purchase from it. A purchase order made here does not count until its
             purchase is recorded.
* duplicate  recorded purchases by the day they were ordered, and proposals with an approval by the
             day they got it. One that is approved and not ordered yet counts whatever its age. The
             unapproved ones do not count: `services.generate` cancelled them just before.

An error in one check fails that check only. It is stored as FAILED with a high severity, logged
and alerted.

`with_risk` and `risk_severity` say how risky a proposal is. Whatever decides on it uses them: a
proposal with a missing check is HIGH, not clean.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from alerts.models import Code
from alerts.services import raise_alert
from audit.services import record_event
from django.db.models import (
    BooleanField,
    Count,
    ExpressionWrapper,
    Min,
    OuterRef,
    Q,
    Subquery,
)
from django.db.models.functions import Coalesce
from django.db.models.lookups import Exact
from django.utils import timezone
from forecasts.batches import log_failure
from history.models import Purchase

from engine.risk import (
    DEFAULT_THRESHOLDS,
    RULES_VERSION,
    EarlierOrder,
    Finding,
    RiskKind,
    RiskSeverity,
    RiskStatus,
    check_duplicate,
    check_new_supplier,
    check_quantity_against_forecast,
    check_unit_price,
    failed,
)

from .models import (
    LINE_RISK_KINDS,
    ORDER_RISK_KINDS,
    WITH_APPROVAL,
    Proposal,
    ProposalLine,
    ProposalRun,
    RiskCheck,
    Source,
    State,
)

logger = logging.getLogger(__name__)

BATCH = 500  # lines per query, rows per insert and per audit event
_LIMITS = DEFAULT_THRESHOLDS


@dataclass
class _ItemFacts:
    costs: list[Decimal] = field(default_factory=list)
    # (supplier, day, quantity, pending)
    orders: list[tuple[int, date, Decimal, bool]] = field(default_factory=list)


def with_risk(proposals: Any) -> Any:
    """Adds high_risk_checks, medium_risk_checks and risk_checked: whether it has every check."""

    def count(rows: Any) -> Coalesce:
        # A subquery each: a join would multiply the rows of the others.
        per_proposal = rows.order_by().values("proposal").annotate(n=Count("pk")).values("n")
        return Coalesce(Subquery(per_proposal), 0)

    checks = RiskCheck.objects.filter(proposal=OuterRef("pk"), revision=OuterRef("revision"))
    of_lines = checks.filter(kind__in=LINE_RISK_KINDS, line__proposal=OuterRef("pk"))
    lines = ProposalLine.objects.filter(proposal=OuterRef("pk"), removed_at__isnull=True)
    # The database allows each kind once for an order and once for a line, in each revision, so
    # counting is enough.
    return proposals.annotate(
        high_risk_checks=count(checks.filter(severity=RiskSeverity.HIGH.value)),
        medium_risk_checks=count(checks.filter(severity=RiskSeverity.MEDIUM.value)),
        risk_checked=ExpressionWrapper(
            Q(Exact(count(checks.filter(kind__in=ORDER_RISK_KINDS)), len(ORDER_RISK_KINDS)))
            & Q(Exact(count(of_lines), count(lines) * len(LINE_RISK_KINDS))),
            output_field=BooleanField(),
        ),
    )


def risk_severity(proposal: Any) -> RiskSeverity | None:
    """The severity of a proposal read through `with_risk`. None: every check passed."""
    if proposal.high_risk_checks or not proposal.risk_checked:
        return RiskSeverity.HIGH
    return RiskSeverity.MEDIUM if proposal.medium_risk_checks else None


def check_proposals(run: ProposalRun, user: Any) -> None:
    """Run and store every check of every proposal of this run. Call it once, in a transaction."""
    _run_checks(list(Proposal.objects.filter(run=run).order_by("pk")), run.pk, run.as_of, user)


def check_edited_proposal(proposal: Proposal, user: Any) -> None:
    """Check its new revision, with the purchases known today. For edits.py, in its transaction."""
    _run_checks([proposal], proposal.run_id, timezone.now().date(), user)


def _run_checks(proposals: Sequence[Proposal], run_id: int, as_of: date, user: Any) -> None:
    suppliers = _supplier_purchases({p.supplier_id for p in proposals}, as_of)
    any_purchases = bool(suppliers) or Purchase.objects.filter(ordered_date__lte=as_of).exists()
    outcomes: Counter[str] = Counter()
    for proposal in proposals:
        checks = [_supplier_check(proposal, suppliers, any_purchases)]
        checks += _line_checks(proposal, as_of)
        _save(proposal, checks, user)
        outcomes.update(check.status for check in checks)
    if outcomes[RiskStatus.FAILED]:
        raise_alert(
            Code.RISK_CHECK_FAILED,
            run=run_id,
            failed=outcomes[RiskStatus.FAILED],
            total=outcomes.total(),
        )


def _supplier_check(
    proposal: Proposal, suppliers: dict[int, tuple[int, date]], any_purchases: bool
) -> RiskCheck:
    count, first = suppliers.get(proposal.supplier_id, (0, None))
    return _check(
        proposal,
        None,
        RiskKind.NEW_SUPPLIER,
        lambda: check_new_supplier(count, first, any_purchases),
    )


def _line_checks(proposal: Proposal, as_of: date) -> Iterator[RiskCheck]:
    lines = list(
        ProposalLine.objects.filter(proposal=proposal, removed_at__isnull=True)
        .select_related("plan")
        .order_by("pk")
    )
    for start in range(0, len(lines), BATCH):
        batch = lines[start : start + BATCH]
        facts = _item_facts(proposal, [line.item_id for line in batch], as_of)
        for line in batch:
            yield from _checks_of_line(proposal, line, facts[line.item_id], as_of)


def _checks_of_line(
    proposal: Proposal, line: ProposalLine, facts: _ItemFacts, as_of: date
) -> Iterator[RiskCheck]:
    def quantity() -> Finding:
        numbers = line.plan.numbers
        needed = None if line.plan.source == Source.MANUAL_RULE else numbers["reorder_point"]
        return check_quantity_against_forecast(
            line.quantity,
            Decimal(numbers["position"]),
            None if needed is None else Decimal(needed),
            _LIMITS,
        )

    def duplicate() -> Finding:
        earlier = [
            EarlierOrder(day, amount, supplier == proposal.supplier_id, pending)
            for supplier, day, amount, pending in facts.orders
        ]
        return check_duplicate(line.quantity, earlier, as_of, _LIMITS)

    yield _check(
        proposal,
        line,
        RiskKind.UNIT_PRICE,
        lambda: check_unit_price(line.unit_cost, facts.costs, _LIMITS),
    )
    yield _check(proposal, line, RiskKind.QUANTITY, quantity)
    yield _check(proposal, line, RiskKind.DUPLICATE, duplicate)


def _check(
    proposal: Proposal, line: ProposalLine | None, kind: RiskKind, run: Callable[[], Finding]
) -> RiskCheck:
    """The outcome of one check, not saved. An unexpected error is a FAILED check."""
    try:
        finding = run()
    except Exception as exc:
        log_failure(logger, f"{kind.value} check of proposal {proposal.pk}", exc)
        finding = failed(kind)
    return RiskCheck(
        proposal=proposal,
        line=line,
        revision=proposal.revision,
        kind=finding.kind.value,
        status=finding.status.value,
        severity=finding.severity and finding.severity.value,
        reason=finding.reason.value,
        rules_version=RULES_VERSION,
        numbers={name: _json(value) for name, value in finding.numbers.items()},
    )


def _json(value: Decimal | int | date | None) -> str | int | None:
    if isinstance(value, date):
        return value.isoformat()
    return str(value) if isinstance(value, Decimal) else value


def _supplier_purchases(supplier_ids: set[int], as_of: date) -> dict[int, tuple[int, date]]:
    rows = (
        Purchase.objects.filter(supplier_id__in=supplier_ids, ordered_date__lte=as_of)
        .order_by()
        .values_list("supplier_id")
        .annotate(Count("pk"), Min("ordered_date"))
    )
    return {supplier_id: (count, first) for supplier_id, count, first in rows}


def _item_facts(
    proposal: Proposal, item_ids: Sequence[int], as_of: date
) -> defaultdict[int, _ItemFacts]:
    facts: defaultdict[int, _ItemFacts] = defaultdict(_ItemFacts)
    costs = Purchase.objects.filter(
        item_id__in=item_ids,
        ordered_date__gt=as_of - timedelta(days=_LIMITS.price_history_days),
        ordered_date__lte=as_of,
        unit_cost__gt=0,
    )
    for item_id, cost in costs.order_by().values_list("item_id", "unit_cost"):
        facts[item_id].costs.append(cost)

    # No upper limit on the date: a purchase with a wrong date in the future hides nothing.
    after = as_of - timedelta(days=_LIMITS.duplicate_days)
    recent = Purchase.objects.filter(item_id__in=item_ids, ordered_date__gt=after)
    for item_id, supplier_id, day, quantity in recent.order_by().values_list(
        "item_id", "supplier_id", "ordered_date", "quantity"
    ):
        facts[item_id].orders.append((supplier_id, day, quantity, False))
    lines = (
        ProposalLine.objects.filter(
            item_id__in=item_ids, proposal__state__in=WITH_APPROVAL, removed_at__isnull=True
        )
        .filter(Q(proposal__state=State.APPROVED) | Q(proposal__approved_at__date__gt=after))
        .exclude(proposal=proposal)
        .select_related("proposal")
    )
    for line in lines:
        other = line.proposal
        facts[line.item_id].orders.append(
            (
                other.supplier_id,
                other.approved_at.date(),
                line.quantity,
                other.state == State.APPROVED,
            )
        )
    return facts


def _save(proposal: Proposal, checks: Sequence[RiskCheck], user: Any) -> None:
    for start in range(0, len(checks), BATCH):
        saved = RiskCheck.objects.bulk_create(checks[start : start + BATCH])
        record_event(
            event_type="risk_check.created",
            actor=user,
            target=proposal,
            payload={
                "count": len(saved),
                "revision": proposal.revision,
                "rules_version": RULES_VERSION,
                "severities": dict(Counter(check.severity or "none" for check in saved)),
                "reasons": dict(Counter(check.reason for check in saved)),
                "ids": [check.pk for check in saved],
            },
        )
