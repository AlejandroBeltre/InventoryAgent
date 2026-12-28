"""What was ordered since a day and what is still open, for the split order and budget checks.

    committed = purchases by the day they were ordered
              + approved proposals that are not ordered yet, whatever their age
              + ordered proposals by the day they were marked as ordered
              without what is recorded as a purchase already
    waiting   = proposals that wait for a decision

A purchase does not name the proposal it came from. So a purchase of the same item and supplier that
was ordered from the approval on is taken as its record, the oldest approval first, up to the amount
of the line. What the purchase does not cover still counts: recording a small one hides nothing.
`positions` matches in a similar way, by line and not by amount.

Days are not limited upwards, so a purchase with a wrong date in the future hides nothing either. An
approval has a UTC time, and the days and months here are those of UTC too. Purchases of every
location count. Amounts are in the currency of the tenant and nothing is converted.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from history.models import Purchase

from .models import WITH_APPROVAL, ProposalLine, State, line_amount
from .positions import TIME_ZONES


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
    # Then the purchases, so that one recorded meanwhile is there itself.
    lines = _lines()
    waiting = [line for line in lines if line.proposal.state == State.PROPOSED]
    # The old ones too: each takes the purchases that record it, and leaves the others.
    approved = [line for line in lines if line.proposal.state != State.PROPOSED]
    start = min([since, *(line.proposal.approved_at.date() - TIME_ZONES for line in approved)])
    purchases: defaultdict[tuple[int, int], deque[_Purchase]] = defaultdict(deque)
    every: list[_Purchase] = []
    rows = Purchase.objects.filter(ordered_date__gte=start).order_by("ordered_date", "pk")
    for item, supplier, category, day, quantity, cost in rows.values_list(
        "item_id", "supplier_id", "item__category_id", "ordered_date", "quantity", "unit_cost"
    ):
        amount = line_amount(quantity, cost)
        purchase = _Purchase(supplier, category, amount, day, left=amount, day=day)
        purchases[item, supplier].append(purchase)
        every.append(purchase)

    found = [
        Spending(proposal.pk, proposal.supplier_id, line.item.category_id, line.amount, None, True)
        for line in waiting
        for proposal in [line.proposal]
    ]
    for line in approved:
        proposal = line.proposal
        left = _not_recorded(
            line.amount,
            purchases[line.item_id, proposal.supplier_id],
            proposal.approved_at.date(),
        )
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


def _not_recorded(amount: Decimal, purchases: deque[_Purchase], approval: date) -> Decimal:
    """What is left of the amount after the purchases from the approval on, which are used up."""
    while purchases and purchases[0].ordered < approval - TIME_ZONES:
        purchases.popleft()  # too early for the later approvals too
    while amount and purchases:
        purchase = purchases[0]
        used = min(amount, purchase.left)
        amount -= used
        purchase.left -= used
        # Its local day can be the one before. The order must not fall between two months.
        purchase.day = max(purchase.day, approval)
        if not purchase.left:
            purchases.popleft()
    return amount
