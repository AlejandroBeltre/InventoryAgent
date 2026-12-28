"""How much stock each item has and how much is on its way.

    on hand  = last count + received + adjustments - sold, each after the day of that count
    on order = ordered, and not received yet
             + approved here, and not recorded as a purchase yet

A count is the stock at the end of its day, as in `engine.stockouts`. Everything is read up to
`as_of`. The result can be negative when a movement is missing; it is reported as it is.

A purchase does not name the proposal it came from. So the oldest approved line of an item and
supplier is taken as recorded by the first purchase of both that was ordered from its approval on,
whatever its quantity, and each purchase settles one line. A purchase made by hand in that time
settles a line too.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import F, Max, OuterRef, Q, Subquery, Sum
from history.models import Purchase, Sale, StockAdjustment, StockRecord

from .models import WITH_APPROVAL, ProposalLine

CHUNK = 500
_ZERO = Decimal(0)
# The approval has a UTC time and the purchase a local date, which can be one day earlier.
_TIME_ZONES = timedelta(days=1)


@dataclass(frozen=True)
class StockPosition:
    on_hand: Decimal | None = None  # None: never counted
    count_date: date | None = None
    on_order: Decimal = _ZERO
    oldest_open_order: date | None = None


def read_positions(
    item_ids: Collection[int], *, location_id: int, as_of: date
) -> dict[int, StockPosition]:
    """The position of each of these items, by item id."""
    # Before the stock: a purchase that is marked received between the two reads is then counted
    # twice, and the next run corrects that. The other way round it would be in neither.
    orders: dict[int, tuple[Decimal, date]] = {}
    for item_id, ordered, quantity in _open_orders(item_ids, location_id, as_of):
        total, oldest = orders.get(item_id, (_ZERO, ordered))
        orders[item_id] = (total + quantity, min(oldest, ordered))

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
            *orders.get(item_id, (_ZERO, None)),
        )
        for item_id in item_ids
    }


def _open_orders(
    item_ids: Collection[int], location_id: int, as_of: date
) -> Iterator[tuple[int, date, Decimal]]:
    """(item, day, quantity) of every purchase not received, by the day it was ordered, and of every
    approved line without its purchase, by the day of its approval.

    Proposals have no location: they are all for the default one, the only one that is planned.
    """
    lines = (
        ProposalLine.objects.filter(
            item_id__in=item_ids, proposal__state__in=WITH_APPROVAL, removed_at__isnull=True
        )
        .order_by("proposal__approved_at", "pk")
        .values_list("item_id", "proposal__supplier_id", "proposal__approved_at", "quantity")
    )
    approved = [(item, supplier, at.date(), quantity) for item, supplier, at, quantity in lines]
    wanted = Q(received_date__isnull=True) | Q(received_date__gt=as_of)
    if approved:
        wanted |= Q(ordered_date__gte=approved[0][2] - _TIME_ZONES)
    # One query for both uses: a purchase recorded between two of them would settle a line without
    # being on order itself.
    purchases = Purchase.objects.filter(
        wanted, item_id__in=item_ids, location_id=location_id, ordered_date__lte=as_of
    ).order_by("ordered_date")
    recorded: defaultdict[tuple[int, int], deque[date]] = defaultdict(deque)
    for item, supplier, ordered, received, quantity in purchases.values_list(
        "item_id", "supplier_id", "ordered_date", "received_date", "quantity"
    ):
        recorded[item, supplier].append(ordered)
        if received is None or received > as_of:
            yield item, ordered, quantity
    for item, supplier, approval, quantity in approved:
        days = recorded[item, supplier]
        while days and days[0] < approval - _TIME_ZONES:
            days.popleft()
        if days:
            days.popleft()
        else:
            yield item, approval, quantity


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
