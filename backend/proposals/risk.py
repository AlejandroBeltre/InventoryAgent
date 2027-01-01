"""The risk checks of the proposals (FR-E1): reads their facts, runs `engine.risk`, stores all.

`check_proposals` runs in the transaction that makes the proposals, so none exists without its
checks, `check_edited_proposal` in the one that edits a proposal, and `recheck_proposal` in the one
that approves it. The rules and their limits are
in `engine.risk`; this module only decides what they see:

* prices     purchases of the item, from any supplier, in the last `price_history_days`. Free ones
             are left out: they say nothing about the price.
* forecast   the reorder point and the stock position in the plan of the line. A manual rule has no
             forecast; a forecast plan without its reorder point is an error.
* supplier   every recorded purchase from it. A purchase order made here does not count until its
             purchase is recorded.
* duplicate  recorded purchases by the day they were ordered, and proposals by the day they were
             marked as ordered. One that is approved and not ordered yet counts whatever its age.
             The unapproved ones do not count: `services.generate` cancelled them just before.
* split      what was ordered from the supplier in the last `split_days`, and every order to it that
             is still open or waits for a decision (spending.py). Purchases have no order number, so
             those of one day count as one order.
* budget     what was ordered in the month of the check, in UTC, and every order that is open or
             waits for a decision, against each cap that covers a line: the tenant's covers
             everything, and a category's the items that are in it now.

The limits are those of the tenant (policies.services.load_risk_thresholds) at the moment of the
check. A stored check keeps the ones it used.

An error in one check fails that check only. It is stored as FAILED with a high severity, logged
and alerted.

`with_risk` and `risk_severity` say how risky a proposal is. Whatever decides on it uses them: a
proposal with a missing check is HIGH, not clean. `earlier_high_risks` says why it was HIGH before.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from alerts.models import Code
from alerts.services import raise_alert
from audit.services import record_event
from catalog.models import Category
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
from policies.services import load_policies, load_risk_thresholds

from engine.risk import (
    RULES_VERSION,
    Budget,
    EarlierOrder,
    Finding,
    RiskKind,
    RiskSeverity,
    RiskStatus,
    RiskThresholds,
    check_budget,
    check_duplicate,
    check_new_supplier,
    check_quantity_against_forecast,
    check_split_order,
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
from .spending import Spending, read_spending

logger = logging.getLogger(__name__)

BATCH = 500  # lines per query, rows per insert and per audit event


@dataclass
class _Facts:
    """What the checks of every proposal of one call share."""

    as_of: date
    suppliers: dict[int, tuple[int, date]]  # purchases from each and the first of them
    any_purchases: bool
    spending: Mapping[int, Sequence[Spending]]  # by supplier
    # The spending of the month, by category. None is everything.
    committed: Mapping[int | None, Decimal]
    waiting: Mapping[int | None, Decimal]  # that of the checked proposals too
    caps: Mapping[int | None, Decimal]
    category_names: Mapping[int, str]


@dataclass
class _ItemFacts:
    costs: list[Decimal] = field(default_factory=list)
    # (supplier, day, quantity, pending)
    orders: list[tuple[int, date, Decimal, bool]] = field(default_factory=list)


def with_risk(proposals: Any) -> Any:
    """Adds high_risk_checks, medium_risk_checks, unchecked_risk_checks (they are medium too) and
    risk_checked: whether it has every check."""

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
        unchecked_risk_checks=count(checks.filter(status=RiskStatus.INSUFFICIENT_DATA.value)),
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


@dataclass(frozen=True)
class EarlierHighRisk:
    """A check that was high risk in an earlier revision of an order that is not high risk now."""

    check: RiskCheck  # as it was the last time that it was HIGH
    found_at: datetime  # when it became HIGH, without a break until then
    cleared_at: datetime
    # Who edited the order just then. None: the checks ran again on the same contents.
    edited_by: Any


def earlier_high_risks(proposal: Any) -> list[EarlierHighRisk]:
    """Why a proposal read through `with_risk` was high risk before, for the approver to see.

    Empty while it is high risk: its checks say so then. An item that was removed counts too. The
    order is that of the checks in a revision, the last cleared first. It changes nothing about who
    may approve and how. A revision that lacked a check was HIGH too, but has nothing to show.
    """
    if proposal.revision == 1 or risk_severity(proposal) == RiskSeverity.HIGH:
        return []
    earlier = RiskCheck.objects.filter(proposal=proposal, revision__lt=proposal.revision)
    last: dict[tuple[str, int | None], tuple[RiskCheck, datetime]] = {}
    for check in (
        earlier.filter(severity=RiskSeverity.HIGH.value)
        .select_related("line")
        .order_by("revision", "pk")
    ):
        key = (check.kind, check.line_id)
        before, found_at = last.get(key, (None, check.created_at))
        if before is not None and before.revision + 1 != check.revision:
            found_at = check.created_at  # it had gone in between
        last[key] = (check, found_at)
    if not last:
        return []
    # Every new revision has new checks: an edit and a re-check are all that makes one.
    checked_at = dict(
        RiskCheck.objects.filter(proposal=proposal)
        .order_by()
        .values_list("revision")
        .annotate(Min("created_at"))
    )
    editors = {edit.revision: edit.edited_by for edit in proposal.edits.select_related("edited_by")}
    found = [
        EarlierHighRisk(
            check, found_at, checked_at[check.revision + 1], editors.get(check.revision + 1)
        )
        for check, found_at in last.values()
    ]
    return sorted(found, key=lambda risk: (-risk.check.revision, risk.check.pk))


def check_proposals(run: ProposalRun, user: Any) -> None:
    """Run and store every check of every proposal of this run. Call it once, in a transaction."""
    _run_checks(list(Proposal.objects.filter(run=run).order_by("pk")), run.pk, run.as_of, user)


def check_edited_proposal(proposal: Proposal, user: Any) -> None:
    """Check its new revision, with the purchases known today. For edits.py, in its transaction."""
    _run_checks([proposal], proposal.run_id, timezone.now().date(), user)


def recheck_proposal(proposal: Proposal, user: Any) -> bool:
    """Run every check again now, on the same contents. For decisions.py, before an approval, in its
    transaction and under its locks.

    True when a check has another status, severity or reason than the stored one, better or worse,
    or was never stored. Only the reasons of two passed checks may differ. The numbers of a HIGH
    check count too: a justification for 1 % over a limit is not one for 300 %. The new outcomes are
    then stored as a new revision of the proposal, and the earlier ones stay as the record of what
    was known before. False writes nothing.
    """
    [(_same, checks)] = _outcomes([proposal], timezone.now().date())
    stored = RiskCheck.objects.filter(proposal=proposal, revision=proposal.revision)
    if _comparable(stored) == _comparable(checks):
        return False
    proposal.revision += 1
    Proposal.objects.checked_write(proposal.pk, revision=proposal.revision)
    for check in checks:
        check.revision = proposal.revision
    _store([(proposal, checks)], proposal.run_id, user)
    return True


def _comparable(checks: Iterable[RiskCheck]) -> dict[Any, Any]:
    return {
        (row.kind, row.line_id): (
            row.status,
            row.severity,
            row.reason if row.severity else None,
            row.numbers if row.severity == RiskSeverity.HIGH.value else None,
        )
        for row in checks
    }


def _run_checks(proposals: Sequence[Proposal], run_id: int, as_of: date, user: Any) -> None:
    _store(_outcomes(proposals, as_of), run_id, user)


def _outcomes(
    proposals: Sequence[Proposal], as_of: date
) -> Iterator[tuple[Proposal, list[RiskCheck]]]:
    """The checks of each proposal, not saved."""
    limits = {code: load_risk_thresholds(code) for code in {p.currency_code for p in proposals}}
    facts = _read_facts(proposals, as_of, max((x.split_days for x in limits.values()), default=1))
    for proposal in proposals:
        checks = _order_checks(proposal, facts, limits[proposal.currency_code])
        checks += _line_checks(proposal, as_of, limits[proposal.currency_code])
        yield proposal, checks


def _store(checked: Iterable[tuple[Proposal, Sequence[RiskCheck]]], run_id: int, user: Any) -> None:
    outcomes: Counter[str] = Counter()
    for proposal, checks in checked:
        _save(proposal, checks, user)
        outcomes.update(check.status for check in checks)
    if outcomes[RiskStatus.FAILED]:
        raise_alert(
            Code.RISK_CHECK_FAILED,
            run=run_id,
            failed=outcomes[RiskStatus.FAILED],
            total=outcomes.total(),
        )


def _read_facts(proposals: Sequence[Proposal], as_of: date, split_days: int) -> _Facts:
    suppliers = _supplier_purchases({p.supplier_id for p in proposals}, as_of)
    caps = load_policies().budget_caps()
    month = as_of.replace(day=1)
    spending = read_spending(min(month, _first_day(as_of, split_days)))
    by_supplier: defaultdict[int, list[Spending]] = defaultdict(list)
    for row in spending:
        by_supplier[row.supplier_id].append(row)
    in_month = [row for row in spending if row.since(month)]
    return _Facts(
        as_of=as_of,
        suppliers=suppliers,
        any_purchases=bool(suppliers) or Purchase.objects.filter(ordered_date__lte=as_of).exists(),
        spending=by_supplier,
        committed=_by_category(row for row in in_month if not row.waiting),
        waiting=_by_category(row for row in in_month if row.waiting),
        caps=caps,
        category_names=dict(Category.objects.filter(pk__in=caps).values_list("pk", "name")),
    )


def _by_category(rows: Iterable[Spending]) -> defaultdict[int | None, Decimal]:
    totals: defaultdict[int | None, Decimal] = defaultdict(Decimal)
    for row in rows:
        # An item without a category counts once, in the total of everything.
        for category_id in {None, row.category_id}:
            totals[category_id] += row.amount
    return totals


def _first_day(as_of: date, days: int) -> date:
    """The first of the last `days` days. An order that is `days` old is not in them."""
    return as_of - timedelta(days=days - 1)


def _own_spending(proposal: Proposal, facts: _Facts) -> list[Spending]:
    """Of the proposal itself. Without any the order checks would pass, so that is an error."""
    own = [row for row in facts.spending[proposal.supplier_id] if row.proposal_id == proposal.pk]
    if not own or not all(row.waiting for row in own):
        raise ValueError(f"proposal {proposal.pk} does not wait for a decision")
    return own


def _order_checks(proposal: Proposal, facts: _Facts, limits: RiskThresholds) -> list[RiskCheck]:
    def new_supplier() -> Finding:
        count, first = facts.suppliers.get(proposal.supplier_id, (0, None))
        return check_new_supplier(count, first, facts.any_purchases)

    def split_order() -> Finding:
        first_day = _first_day(facts.as_of, limits.split_days)
        own = sum((row.amount for row in _own_spending(proposal, facts)), Decimal(0))
        others: defaultdict[tuple[int | None, date | None], Decimal] = defaultdict(Decimal)
        for row in facts.spending[proposal.supplier_id]:
            if row.proposal_id != proposal.pk and row.since(first_day):
                others[row.proposal_id, row.day] += row.amount
        return check_split_order(own, list(others.values()), limits)

    def budget() -> Finding:
        return check_budget(facts.as_of.replace(day=1), _budgets(proposal, facts))

    return [
        _check(proposal, None, RiskKind.NEW_SUPPLIER, new_supplier),
        _check(proposal, None, RiskKind.SPLIT_ORDER, split_order),
        _check(proposal, None, RiskKind.BUDGET_CAP, budget),
    ]


def _budgets(proposal: Proposal, facts: _Facts) -> list[Budget]:
    """The caps that cover a line of the proposal, the tenant's first."""
    order = _by_category(_own_spending(proposal, facts))
    return [
        Budget(
            cap=facts.caps[category_id],
            order=order[category_id],
            committed=facts.committed.get(category_id, Decimal(0)),
            waiting=facts.waiting[category_id] - order[category_id],
            category=None if category_id is None else facts.category_names[category_id],
        )
        for category_id in sorted(facts.caps, key=lambda pk: pk or 0)
        if category_id in order
    ]


def _line_checks(proposal: Proposal, as_of: date, limits: RiskThresholds) -> Iterator[RiskCheck]:
    lines = list(
        ProposalLine.objects.filter(proposal=proposal, removed_at__isnull=True)
        .select_related("plan")
        .order_by("pk")
    )
    for start in range(0, len(lines), BATCH):
        batch = lines[start : start + BATCH]
        facts = _item_facts(proposal, [line.item_id for line in batch], as_of, limits)
        for line in batch:
            yield from _checks_of_line(proposal, line, facts[line.item_id], as_of, limits)


def _checks_of_line(
    proposal: Proposal,
    line: ProposalLine,
    facts: _ItemFacts,
    as_of: date,
    limits: RiskThresholds,
) -> Iterator[RiskCheck]:
    def quantity() -> Finding:
        numbers = line.plan.numbers
        needed = None if line.plan.source == Source.MANUAL_RULE else numbers["reorder_point"]
        return check_quantity_against_forecast(
            line.quantity,
            Decimal(numbers["position"]),
            None if needed is None else Decimal(needed),
            limits,
        )

    def duplicate() -> Finding:
        earlier = [
            EarlierOrder(day, amount, supplier == proposal.supplier_id, pending)
            for supplier, day, amount, pending in facts.orders
        ]
        return check_duplicate(line.quantity, earlier, as_of, limits)

    yield _check(
        proposal,
        line,
        RiskKind.UNIT_PRICE,
        lambda: check_unit_price(line.unit_cost, facts.costs, limits),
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


def _json(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [{name: _json(inner) for name, inner in entry.items()} for entry in value]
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
    proposal: Proposal, item_ids: Sequence[int], as_of: date, limits: RiskThresholds
) -> defaultdict[int, _ItemFacts]:
    facts: defaultdict[int, _ItemFacts] = defaultdict(_ItemFacts)
    costs = Purchase.objects.filter(
        item_id__in=item_ids,
        ordered_date__gt=as_of - timedelta(days=limits.price_history_days),
        ordered_date__lte=as_of,
        unit_cost__gt=0,
    )
    for item_id, cost in costs.order_by().values_list("item_id", "unit_cost"):
        facts[item_id].costs.append(cost)

    # No upper limit on the date: a purchase with a wrong date in the future hides nothing.
    after = as_of - timedelta(days=limits.duplicate_days)
    recent = Purchase.objects.filter(item_id__in=item_ids, ordered_date__gt=after)
    for item_id, supplier_id, day, quantity in recent.order_by().values_list(
        "item_id", "supplier_id", "ordered_date", "quantity"
    ):
        facts[item_id].orders.append((supplier_id, day, quantity, False))
    lines = (
        ProposalLine.objects.filter(
            item_id__in=item_ids, proposal__state__in=WITH_APPROVAL, removed_at__isnull=True
        )
        .filter(Q(proposal__state=State.APPROVED) | Q(proposal__state_changed_at__date__gt=after))
        .exclude(proposal=proposal)
        .select_related("proposal")
    )
    for line in lines:
        other = line.proposal
        facts[line.item_id].orders.append(
            (
                other.supplier_id,
                other.state_changed_at.date(),  # to approved or to ordered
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
