"""What was ordered since a day and what is still open, for the split order and budget checks.

    committed = purchases by the day they were ordered
              + proposals with an approval by the day they got it, without what is recorded as a
                purchase already. One that is approved and not ordered yet counts whatever its age.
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

from django.db.models import Q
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
    day: date | None  # when it was ordered or approved. None: still open, so it always counts
    waiting: bool = False

    def since(self, day: date) -> bool:
        return self.day is None or self.day >= day


def read_spending(since: date) -> list[Spending]:
    """Every order of the current tenant from this day on, and every open one."""
    approved = ProposalLine.objects.filter(
        proposal__state__in=WITH_APPROVAL, removed_at__isnull=True
    )
    wanted = approved.filter(
        Q(proposal__state=State.APPROVED) | Q(proposal__approved_at__date__gte=since)
    )
    oldest = (
        wanted.order_by("proposal__approved_at")
        .values_list("proposal__approved_at", flat=True)
        .first()
    )
    # Every approval from the oldest one that counts: each takes the purchases that record it.
    lines = [] if oldest is None else _lines(approved.filter(proposal__approved_at__gte=oldest))
    start = since if oldest is None else min(since, oldest.date() - TIME_ZONES)

    found: list[Spending] = []
    recorded: defaultdict[tuple[int, int], deque[tuple[date, Decimal]]] = defaultdict(deque)
    purchases = Purchase.objects.filter(ordered_date__gte=start).order_by("ordered_date", "pk")
    for item, supplier, category, day, quantity, cost in purchases.values_list(
        "item_id", "supplier_id", "item__category_id", "ordered_date", "quantity", "unit_cost"
    ):
        amount = line_amount(quantity, cost)
        recorded[item, supplier].append((day, amount))
        if day >= since:
            found.append(Spending(None, supplier, category, amount, day))

    for line in lines:
        proposal = line.proposal
        approval = proposal.approved_at.date()
        left = _not_recorded(
            line.amount, recorded[line.item_id, proposal.supplier_id], approval - TIME_ZONES
        )
        open_day = None if proposal.state == State.APPROVED else approval
        if left and (open_day is None or open_day >= since):
            found.append(
                Spending(proposal.pk, proposal.supplier_id, line.item.category_id, left, open_day)
            )
    waiting = ProposalLine.objects.filter(proposal__state=State.PROPOSED, removed_at__isnull=True)
    found += [
        Spending(
            line.proposal_id,
            line.proposal.supplier_id,
            line.item.category_id,
            line.amount,
            None,
            waiting=True,
        )
        for line in _lines(waiting)
    ]
    return found


def _lines(lines: Any) -> list[Any]:
    """By the time of the approval, without the texts and numbers that nothing here reads."""
    return list(
        lines.select_related("proposal", "item")
        .only(
            "quantity",
            "unit_cost",
            "item",
            "proposal",
            "item__category_id",
            "proposal__supplier_id",
            "proposal__state",
            "proposal__approved_at",
        )
        .order_by("proposal__approved_at", "pk")
    )


def _not_recorded(amount: Decimal, purchases: deque[tuple[date, Decimal]], start: date) -> Decimal:
    """What is left of the amount after the purchases from `start` on, which are used up."""
    while purchases and purchases[0][0] < start:
        purchases.popleft()  # too early for the later approvals too
    while amount and purchases:
        day, available = purchases.popleft()
        used = min(amount, available)
        amount -= used
        if available > used:
            purchases.appendleft((day, available - used))
    return amount
