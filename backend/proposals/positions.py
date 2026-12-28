"""How much stock each item has and how much is on its way.

    on hand  = last count + received + adjustments - sold, each after the day of that count
    on order = ordered, and not received yet
             + approved here, and not recorded as a purchase yet

A count is the stock at the end of its day, as in `engine.stockouts`. Everything is read up to
`as_of`. The result can be negative when a movement is missing; it is reported as it is.

A purchase can name its proposal (S5-08). It then records that one and no other, up to its quantity,
and what it does not cover stays on order. When a person cancelled that order, nobody waits for its
purchases, so they are not on order either: those up to the day of the cancellation, the oldest
first, up to the quantity of the line. More than that stays on order. If one arrives after all, its
received date adds the stock.

A purchase that names none, such as an imported one, is matched by a guess: the oldest approved line
of its item and supplier that no purchase names is taken as recorded by the first purchase that was
ordered from its approval on, whatever its quantity. Each purchase settles one line. The lines of an
order that was cancelled after its approval take part too, for the purchases up to that day.
Otherwise the purchase of a cancelled order would settle, and so hide, another order.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from catalog.models import Item, Supplier
from django.db.models import F, Max, Min, OuterRef, Q, Subquery, Sum
from history.models import Purchase, Sale, StockAdjustment, StockRecord

from .models import WITH_APPROVAL, Proposal, ProposalLine

CHUNK = 500
_ZERO = Decimal(0)
# The approval has a UTC time and the purchase a local date, which can be one day earlier.
TIME_ZONES = timedelta(days=1)


@dataclass(frozen=True)
class StockPosition:
    on_hand: Decimal | None = None  # None: never counted
    count_date: date | None = None
    on_order: Decimal = _ZERO
    oldest_open_order: date | None = None
    # The part of on_order that is approved here and not recorded as a purchase, and its proposals.
    approved_open: Decimal = _ZERO
    open_proposals: tuple[int, ...] = ()


@dataclass(frozen=True)
class CancelledLine:
    """A line of an order that was cancelled after its approval."""

    proposal_id: int
    item_id: int
    supplier_id: int
    quantity: Decimal
    amount: Decimal
    approved_at: datetime
    cancelled_at: datetime

    @property
    def last_day(self) -> date:
        """Of a purchase that can still belong to it."""
        return self.cancelled_at.date() + TIME_ZONES


def read_positions(
    item_ids: Collection[int], *, location_id: int, as_of: date
) -> dict[int, StockPosition]:
    """The position of each of these items, by item id."""
    # Before the stock: a purchase that is marked received between the two reads is then counted
    # twice, and the next run corrects that. The other way round it would be in neither.
    orders: defaultdict[int, list[tuple[date, Decimal, int | None]]] = defaultdict(list)
    for item_id, ordered, quantity, proposal_id in _open_orders(item_ids, location_id, as_of):
        orders[item_id].append((ordered, quantity, proposal_id))

    counts = _last_counts(item_ids, location_id, as_of)
    on_hand = {item_id: level for item_id, (_day, level) in counts.items()}
    # Items with a similar count date go together, so that a query reads few rows that it then
    # leaves out.
    by_date = sorted(counts, key=lambda item_id: (counts[item_id][0], item_id))
    for start in range(0, len(by_date), CHUNK):
        chunk = by_date[start : start + CHUNK]
        since = {item_id: counts[item_id][0] for item_id in chunk}
        for item_id, change in _changes(since, location_id, as_of):
            on_hand[item_id] += change
    return {
        item_id: StockPosition(
            on_hand.get(item_id),
            counts[item_id][0] if item_id in counts else None,
            sum((quantity for _day, quantity, _proposal in orders[item_id]), _ZERO),
            min((day for day, _quantity, _proposal in orders[item_id]), default=None),
            sum((quantity for _day, quantity, proposal in orders[item_id] if proposal), _ZERO),
            tuple(sorted({proposal for _day, _quantity, proposal in orders[item_id] if proposal})),
        )
        for item_id in item_ids
    }


def cancelled_lines(**where: Any) -> list[CancelledLine]:
    """Of every order that was cancelled after its approval, or of those that match."""
    lines = ProposalLine.objects.filter(
        proposal__cancellations__isnull=False, removed_at__isnull=True, **where
    ).annotate(
        approved=Max("proposal__approvals__approved_at"),
        cancelled=Max("proposal__cancellations__cancelled_at"),
    )
    return [
        CancelledLine(
            line.proposal_id,
            line.item_id,
            line.proposal.supplier_id,
            line.quantity,
            line.amount,
            line.approved,
            line.cancelled,
        )
        for line in lines.select_related("proposal").order_by("approved", "pk")
    ]


def can_be_recorded_on(proposal: Proposal, ordered: date) -> bool:
    """Whether a purchase of this day can name the proposal: not one from before its first approval,
    which an edit does not change, nor from after its cancellation."""
    times = Proposal.objects.filter(pk=proposal.pk).aggregate(
        approved=Min("approvals__approved_at"), cancelled=Max("cancellations__cancelled_at")
    )
    approved, cancelled = times["approved"], times["cancelled"]
    return (
        approved is not None
        and ordered >= approved.date() - TIME_ZONES
        and (cancelled is None or ordered <= cancelled.date() + TIME_ZONES)
    )


def can_be_recorded(proposal: Proposal, supplier: Supplier, item: Item) -> bool:
    """Whether a purchase of this item from this supplier can name the proposal: an order that is
    approved or ordered, or that was cancelled after that, because it can still be delivered."""
    return (
        (proposal.state in WITH_APPROVAL or proposal.cancellations.exists())
        and proposal.supplier_id == supplier.pk
        and proposal.lines.filter(item=item, removed_at__isnull=True).exists()
    )


def _open_orders(
    item_ids: Collection[int], location_id: int, as_of: date
) -> Iterator[tuple[int, date, Decimal, int | None]]:
    """(item, day, quantity, None) of every purchase not received, by the day it was ordered, and
    (item, day, quantity, proposal) of what no purchase records of every approved line, by the day
    of its approval.

    Proposals have no location: they are all for the default one, the only one that is planned.
    """
    lines = (
        ProposalLine.objects.filter(
            item_id__in=item_ids, proposal__state__in=WITH_APPROVAL, removed_at__isnull=True
        )
        .order_by("proposal__approved_at", "pk")
        .values_list(
            "item_id", "proposal__supplier_id", "proposal__approved_at", "quantity", "proposal_id"
        )
    )
    approved = list(lines)
    open_ids = {row[4] for row in approved}  # without one that is cancelled between the queries
    cancelled = [
        line for line in cancelled_lines(item_id__in=item_ids) if line.proposal_id not in open_ids
    ]
    wanted = Q(received_date__isnull=True) | Q(received_date__gt=as_of) | Q(proposal__isnull=False)
    approvals = [row[2] for row in approved] + [line.approved_at for line in cancelled]
    if approvals:
        wanted |= Q(ordered_date__gte=min(approvals).date() - TIME_ZONES)
    # One query for every use: a purchase recorded between two of them would settle a line without
    # being on order itself. One that names its order settles it from any location.
    purchases = Purchase.objects.filter(
        wanted,
        Q(location_id=location_id) | Q(proposal__isnull=False),
        item_id__in=item_ids,
        ordered_date__lte=as_of,
    ).order_by("ordered_date", "pk")
    named: defaultdict[tuple[int, int], Decimal] = defaultdict(Decimal)
    # What nobody waits for any more of a cancelled order: its last day and the quantity.
    dropped = {
        (line.proposal_id, line.item_id): (line.last_day, line.quantity) for line in cancelled
    }
    recorded: defaultdict[tuple[int, int], deque[date]] = defaultdict(deque)
    for (
        item,
        supplier,
        location,
        ordered,
        received,
        quantity,
        proposal,
    ) in purchases.values_list(
        "item_id",
        "supplier_id",
        "location_id",
        "ordered_date",
        "received_date",
        "quantity",
        "proposal_id",
    ):
        if proposal is None:
            recorded[item, supplier].append(ordered)
        else:
            named[proposal, item] += quantity
            last_day, left = dropped.get((proposal, item), (date.min, _ZERO))
            if ordered <= last_day:
                dropped[proposal, item] = last_day, max(left - quantity, _ZERO)
                quantity = max(quantity - left, _ZERO)
        is_open = received is None or received > as_of
        if quantity and is_open and location == location_id:
            yield item, ordered, quantity, None

    # By the time of the approval, each with the last day of a purchase that can record it.
    guessed: list[tuple[datetime, int, int, date, Decimal, int | None]] = []
    for item, supplier, approval, quantity, proposal in approved:
        if (proposal, item) not in named:
            guessed.append((approval, item, supplier, as_of, quantity, proposal))
        elif (left := quantity - named[proposal, item]) > 0:
            yield item, approval.date(), left, proposal
    for line in cancelled:
        if (line.proposal_id, line.item_id) not in named:
            row = (line.approved_at, line.item_id, line.supplier_id, line.last_day, _ZERO, None)
            guessed.append(row)
    for approval, item, supplier, last_day, quantity, proposal in sorted(
        guessed, key=lambda row: row[0]
    ):
        days = recorded[item, supplier]
        while days and days[0] < approval.date() - TIME_ZONES:
            days.popleft()
        if days and days[0] <= last_day:
            days.popleft()
        elif proposal is not None:
            yield item, approval.date(), quantity, proposal


def _last_counts(
    item_ids: Collection[int], location_id: int, as_of: date
) -> dict[int, tuple[date, Decimal]]:
    counts = StockRecord.objects.filter(location_id=location_id, as_of_date__lte=as_of)
    last = (
        counts.filter(item_id=OuterRef("item_id"))
        .order_by()
        .values("item_id")
        .annotate(day=Max("as_of_date"))
        .values("day")
    )
    rows = (
        counts.filter(item_id__in=item_ids)
        .annotate(last_day=Subquery(last))
        .filter(as_of_date=F("last_day"))
    )
    return {
        item_id: (day, level)
        for item_id, day, level in rows.values_list("item_id", "as_of_date", "on_hand")
    }


def _changes(
    since: dict[int, date], location_id: int, as_of: date
) -> Iterator[tuple[int, Decimal]]:
    kinds: tuple[tuple[Any, str, str, int], ...] = (
        (Sale, "date", "quantity", -1),
        (Purchase, "received_date", "quantity", 1),
        (StockAdjustment, "date", "delta", 1),
    )
    for model, day, quantity, sign in kinds:
        rows = model.objects.filter(
            item_id__in=since,
            location_id=location_id,
            **{f"{day}__gt": min(since.values()), f"{day}__lte": as_of},
        )
        totals = rows.order_by().values_list("item_id", day).annotate(Sum(quantity))
        for item_id, on, total in totals:
            if on > since[item_id]:
                yield item_id, sign * total
