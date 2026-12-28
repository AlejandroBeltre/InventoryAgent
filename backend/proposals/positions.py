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

from collections import defaultdict
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import F, Max, Min, OuterRef, Q, Subquery, Sum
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

    open_orders = (
        Purchase.objects.filter(
            Q(received_date__isnull=True) | Q(received_date__gt=as_of),
            item_id__in=item_ids,
            location_id=location_id,
            ordered_date__lte=as_of,
        )
        .order_by()
        .values_list("item_id")
        .annotate(Sum("quantity"), Min("ordered_date"))
    )
    orders = {item_id: (quantity, oldest) for item_id, quantity, oldest in open_orders}
    for item_id, approved, quantity in _approved_not_recorded(item_ids, location_id, as_of):
        total, oldest = orders.get(item_id, (_ZERO, approved))
        orders[item_id] = (total + quantity, min(oldest, approved))
    return {
        item_id: StockPosition(
            on_hand.get(item_id),
            counts[item_id][0] if item_id in counts else None,
            *orders.get(item_id, (_ZERO, None)),
        )
        for item_id in item_ids
    }


def _approved_not_recorded(
    item_ids: Collection[int], location_id: int, as_of: date
) -> Iterator[tuple[int, date, Decimal]]:
    """(item, day of the approval, quantity) of the approved lines without their purchase.

    Proposals have no location: they are all for the default one, the only one that is planned.
    """
    lines = (
        ProposalLine.objects.filter(item_id__in=item_ids, proposal__state__in=WITH_APPROVAL)
        .order_by("proposal__approved_at", "pk")
        .values_list("item_id", "proposal__supplier_id", "proposal__approved_at", "quantity")
    )
    approved = [(item, supplier, at.date(), quantity) for item, supplier, at, quantity in lines]
    if not approved:
        return
    recorded: defaultdict[tuple[int, int], list[date]] = defaultdict(list)
    purchases = Purchase.objects.filter(
        item_id__in={item for item, *_rest in approved},
        location_id=location_id,
        ordered_date__gte=approved[0][2] - _TIME_ZONES,
        ordered_date__lte=as_of,
    )
    # The newest first, so that pop() gives the oldest.
    for item, supplier, day in purchases.order_by("-ordered_date").values_list(
        "item_id", "supplier_id", "ordered_date"
    ):
        recorded[item, supplier].append(day)
    for item, supplier, approval, quantity in approved:
        days = recorded[item, supplier]
        while days and days[-1] < approval - _TIME_ZONES:
            days.pop()
        if days:
            days.pop()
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
