"""What was ordered since a day and what is still open, for the split order and budget checks.

    committed = purchases by the day they were ordered
              + approved proposals that are not ordered yet, whatever their age
              + ordered proposals by the day they were marked as ordered
              without what is recorded as a purchase already
    waiting   = proposals that wait for a decision

A purchase that names its proposal records that one and no other. What counts of the line is the
larger of the quantity that its purchases do not cover, at the approved cost, and the approved
amount less theirs. So a cheap purchase frees no budget, and a dear one covers no units that it does
not have. When the real price was lower, the approved amount counts. A purchase that names none is
matched by a guess, as in `positions` but by amount and not by line: one of the same item and
supplier that was ordered from the approval on is taken as the record, the oldest approval first, up
to the amount of the line. What the purchase does not cover still counts: recording a small one
hides nothing. An order that was cancelled after its approval keeps the purchases up to that day, so
that they do not pass to another order. A recorded purchase always counts itself, also that of a
cancelled order.

Days are not limited upwards, so a purchase with a wrong date in the future hides nothing either. An
approval has a UTC time, and the days and months here are those of UTC too. Purchases of every
location count. Amounts are in the currency of the tenant and nothing is converted.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.db.models import Q
from history.models import Purchase

from .models import WITH_APPROVAL, ProposalLine, State, line_amount
from .positions import TIME_ZONES, CancelledLine, cancelled_lines


@dataclass(frozen=True)
class Spending:
    """The amount of one line of an order."""

    proposal_id: int | None  # None: a recorded purchase
    supplier_id: int
    category_id: int | None  # of the item, as it is now
    amount: Decimal
    day: date | None  # when it was ordered. None: still open, so it always counts
    waiting: bool = False

    def since(self, day: date) -> bool:
        return self.day is None or self.day >= day


@dataclass
class _Purchase:
    supplier_id: int
    category_id: int | None
    amount: Decimal
    ordered: date
    left: Decimal  # what no approval has used
    day: date  # when it counts


def read_spending(since: date) -> list[Spending]:
    """Every order of the current tenant from this day on, and every open one."""
    # One query for all the states: between two, a proposal could go from one to the other unseen.
    # Then the purchases, so that one recorded meanwhile is there itself. The cancelled orders only
    # keep their purchases from the others.
    lines = _lines()
    waiting = [line for line in lines if line.proposal.state == State.PROPOSED]
    # The old ones too: each takes the purchases that record it, and leaves the others.
    approved = [line for line in lines if line.proposal.state != State.PROPOSED]
    start = min([since, *(line.proposal.approved_at.date() - TIME_ZONES for line in approved)])
    open_ids = {line.proposal_id for line in approved}  # one may be cancelled after that query
    cancelled = [
        line
        for line in cancelled_lines()
        if line.last_day >= start and line.proposal_id not in open_ids
    ]
    start = min([start, *(line.approved_at.date() - TIME_ZONES for line in cancelled)])
    purchases: defaultdict[tuple[int, int], deque[_Purchase]] = defaultdict(deque)
    every: list[_Purchase] = []
    named: defaultdict[tuple[int, int], list[tuple[Decimal, _Purchase]]] = defaultdict(list)
    rows = Purchase.objects.filter(Q(ordered_date__gte=start) | Q(proposal__isnull=False)).order_by(
        "ordered_date", "pk"
    )
    for item, supplier, category, day, quantity, cost, order in rows.values_list(
        "item_id",
        "supplier_id",
        "item__category_id",
        "ordered_date",
        "quantity",
        "unit_cost",
        "proposal_id",
    ):
        amount = line_amount(quantity, cost)
        purchase = _Purchase(supplier, category, amount, day, left=amount, day=day)
        if order is None:
            purchases[item, supplier].append(purchase)
        else:
            named[order, item].append((quantity, purchase))
        every.append(purchase)

    found = [
        Spending(proposal.pk, proposal.supplier_id, line.item.category_id, line.amount, None, True)
        for line in waiting
        for proposal in [line.proposal]
    ]
    # Those that a purchase names first, and then the guesses, the oldest approval first.
    guesses: list[tuple[datetime, Any]] = [
        (line.approved_at, line)
        for line in cancelled
        if (line.proposal_id, line.item_id) not in named
    ]
    left_of: dict[int, Decimal] = {}
    for line in approved:
        if own := named.get((line.proposal_id, line.item_id)):
            units = line.quantity - sum(quantity for quantity, _purchase in own)
            left_of[line.pk] = max(
                line_amount(max(units, Decimal(0)), line.unit_cost),
                line.amount - sum(purchase.amount for _quantity, purchase in own),
                Decimal(0),
            )
            for _quantity, purchase in own:
                purchase.day = max(purchase.day, line.proposal.approved_at.date())
        else:
            guesses.append((line.proposal.approved_at, line))
    for approval, line in sorted(guesses, key=lambda guess: guess[0]):
        if isinstance(line, CancelledLine):
            candidates = purchases[line.item_id, line.supplier_id]
            _not_recorded(line.amount, candidates, approval.date(), line.last_day)
        else:
            candidates = purchases[line.item_id, line.proposal.supplier_id]
            left_of[line.pk] = _not_recorded(line.amount, candidates, approval.date())
    for line in approved:
        proposal = line.proposal
        left = left_of[line.pk]
        day = None if proposal.state == State.APPROVED else proposal.state_changed_at.date()
        if left and (day is None or day >= since):
            found.append(
                Spending(proposal.pk, proposal.supplier_id, line.item.category_id, left, day)
            )
    found += [
        Spending(None, purchase.supplier_id, purchase.category_id, purchase.amount, purchase.day)
        for purchase in every
        if purchase.day >= since
    ]
    return found


def _lines() -> list[Any]:
    """Of every order that waits, is approved or is ordered, by the time of the approval."""
    return list(
        ProposalLine.objects.filter(
            proposal__state__in=[State.PROPOSED, *WITH_APPROVAL], removed_at__isnull=True
        )
        .select_related("proposal", "item")
        .only(  # not the texts and numbers that nothing here reads
            "quantity",
            "unit_cost",
            "item",
            "proposal",
            "item__category_id",
            "proposal__supplier_id",
            "proposal__state",
            "proposal__state_changed_at",
            "proposal__approved_at",
        )
        .order_by("proposal__approved_at", "pk")
    )


def _not_recorded(
    amount: Decimal, purchases: deque[_Purchase], approval: date, last_day: date = date.max
) -> Decimal:
    """What is left of the amount after the purchases from the approval on, which are used up."""
    while purchases and purchases[0].ordered < approval - TIME_ZONES:
        purchases.popleft()  # too early for the later approvals too
    while amount and purchases and purchases[0].ordered <= last_day:
        purchase = purchases[0]
        used = min(amount, purchase.left)
        amount -= used
        purchase.left -= used
        # Its local day can be the one before. The order must not fall between two months.
        purchase.day = max(purchase.day, approval)
        if not purchase.left:
            purchases.popleft()
    return amount
