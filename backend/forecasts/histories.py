"""Read a client's records into the inputs of the engine (FR-B4, FR-C5).

`read_records` is the one step between the database and `engine.weekly` and `engine.tiers`. The run
job uses it, and so can anything else that needs the same inputs, such as a backtest.

Records dated after the cutoff are left out here. Deleted records are never seen, because every
query starts from the live manager of its own model.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from catalog.models import SupplierPart
from django.db.models import Max
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord

from engine.stockouts import (
    RecordedPeriod,
    SkuStockHistory,
    StockAdjustmentEntry,
    StockCount,
)
from engine.tiers import PurchaseEntry
from engine.weekly import SaleEntry, SkuHistory

from .keys import series_key


@dataclass(frozen=True)
class ItemRecords:
    """What the engine reads about one item at one location."""

    history: SkuHistory
    purchases: tuple[PurchaseEntry, ...]
    # The longest of its active supplier parts, so that the horizon covers every supplier an order
    # could go to. None: no active part of an active supplier, so the lead time is unknown.
    lead_time_days: int | None


def read_records(
    item_ids: Collection[int], *, location_id: int, cutoff: date
) -> dict[int, ItemRecords]:
    """The records of these items up to the cutoff, by item id. An item without any is there too.

    Six queries, whatever the number of items. Everything is read into memory, so ask for some
    items at a time.
    """
    where: dict[str, Any] = {"item_id__in": item_ids, "location_id": location_id}
    sales = Sale.objects.filter(date__lte=cutoff, **where).order_by("date", "id")
    counts = StockRecord.objects.filter(as_of_date__lte=cutoff, **where).order_by("as_of_date")
    changes = StockAdjustment.objects.filter(date__lte=cutoff, **where).order_by("date", "id")
    outs = StockoutPeriod.objects.filter(start_date__lte=cutoff, **where).order_by("start_date")
    bought = Purchase.objects.filter(ordered_date__lte=cutoff, **where).order_by(
        "ordered_date", "id"
    )
    lead_times = dict(
        SupplierPart.objects.filter(item_id__in=item_ids, is_active=True, supplier__is_active=True)
        .values_list("item_id")
        .annotate(Max("lead_time_days"))
    )

    sales_of = _by_item(sales.values_list("item_id", "date", "quantity"), SaleEntry)
    counts_of = _by_item(
        counts.values_list("item_id", "as_of_date", "on_hand", "is_stockout"), StockCount
    )
    changes_of = _by_item(changes.values_list("item_id", "date", "delta"), StockAdjustmentEntry)
    outs_of = _by_item(outs.values_list("item_id", "start_date", "end_date"), RecordedPeriod)
    bought_of = _by_item(
        bought.values_list("item_id", "ordered_date", "received_date"), PurchaseEntry
    )
    return {
        item_id: ItemRecords(
            history=SkuHistory(
                SkuStockHistory(
                    series_key(item_id, location_id),
                    counts_of[item_id],
                    changes_of[item_id],
                    outs_of[item_id],
                ),
                sales_of[item_id],
            ),
            purchases=tuple(bought_of[item_id]),
            lead_time_days=lead_times.get(item_id),
        )
        for item_id in item_ids
    }


def client_last_sale(*, location_id: int, cutoff: date) -> date | None:
    """The date of the last sale of any item up to the cutoff, inactive items included: it says how
    far the client has sent its sales. None without any sale."""
    sales = Sale.objects.filter(location_id=location_id, date__lte=cutoff)
    last: date | None = sales.aggregate(last=Max("date"))["last"]
    return last


def _by_item(rows: Iterable[tuple[Any, ...]], entry: Any) -> defaultdict[int, list[Any]]:
    grouped: defaultdict[int, list[Any]] = defaultdict(list)
    for item_id, *values in rows:
        grouped[item_id].append(entry(*values))
    return grouped
