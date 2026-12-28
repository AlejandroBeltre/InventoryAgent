"""How much stock each item has and how much is on its way.

    on hand  = last count + received + adjustments - sold, each after the day of that count
    on order = ordered, and not received yet

A count is the stock at the end of its day, as in `engine.stockouts`. Everything is read up to
`as_of`. The result can be negative when a movement is missing; it is reported as it is.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from django.db.models import F, Max, Min, OuterRef, Q, Subquery, Sum
from history.models import Purchase, Sale, StockAdjustment, StockRecord

CHUNK = 500
_ZERO = Decimal(0)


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
    return {
        item_id: StockPosition(
            on_hand.get(item_id),
            counts[item_id][0] if item_id in counts else None,
            *orders.get(item_id, (_ZERO, None)),
        )
        for item_id in item_ids
    }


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
