"""REST endpoints for sales, purchases, stock counts, stock adjustments and stockout periods
(FR-B2, FR-B4, FR-B5, FR-G1).

Built on the S2-03 catalog mixins, so the rules are the same: the tenant comes from the caller,
reads need Action.VIEW and writes Action.EDIT_DATA (admin and buyer), strict list parameters,
CatalogPagination (25 per page, 100 at most), ONE audit event per successful mutation in the same
transaction, a refusal records nothing, a unique-constraint race is a 400.

There is NO delete route for any history record (DELETE is 405; owner decision Q14, 2026-12-21). A
mistake is corrected by an update or by a StockAdjustment. Only support can mark a record deleted
(support/services.py); the default manager then hides it, so it is a 404 here. Rows are ordered
by their date, then id.
"""

from __future__ import annotations

from typing import Any

from catalog.filters import QueryFilter, parse_bool_param, parse_id_param
from catalog.models import Item
from catalog.views import CreateMixin, ListMixin, RetrieveMixin, UpdateMixin
from django.db.models import OuterRef, Q, Subquery
from django.utils.functional import cached_property
from forecasts import summaries
from forecasts.models import ForecastRun
from forecasts.runs import latest_completed_run

from .filters import (
    DATE_FROM,
    DATE_TO,
    check_date_range_order,
    choice_param,
    date_range_filters,
    item_location_filters,
    parse_date_param,
    parse_not_received,
)
from .models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from .serializers import (
    PurchaseSerializer,
    SaleSerializer,
    StockAdjustmentSerializer,
    StockoutPeriodSerializer,
    StockOverviewSerializer,
    StockRecordSerializer,
)

TIER = "tier"
FORECAST_STATUS = "forecast_status"


class HistoryViewSet(ListMixin, RetrieveMixin, CreateMixin, UpdateMixin):
    """List, retrieve, create, update. No delete."""

    def filter_queryset(self, queryset: Any) -> Any:
        if self.action == "list":
            check_date_range_order(self.request.query_params)
        return super().filter_queryset(queryset)


class SaleViewSet(HistoryViewSet):
    serializer_class = SaleSerializer
    search_fields = ["item__sku", "item__name", "location__code"]
    ordering_map = {
        "id": "id",
        "date": "date",
        "item_sku": "item__sku",
        "location_code": "location__code",
        "quantity": "quantity",
        "unit_price": "unit_price",
    }
    default_ordering = ["date"]
    query_filters = {**item_location_filters(), **date_range_filters("date")}

    def get_queryset(self) -> Any:
        return Sale.objects.select_related("item", "location")


class PurchaseViewSet(HistoryViewSet):
    """`date_from` and `date_to` filter the ORDERED date. `received=false` lists what is pending."""

    serializer_class = PurchaseSerializer
    search_fields = ["item__sku", "item__name", "supplier__name", "location__code"]
    ordering_map = {
        "id": "id",
        "ordered_date": "ordered_date",
        "received_date": "received_date",
        "item_sku": "item__sku",
        "supplier_name": "supplier__name",
        "location_code": "location__code",
        "quantity": "quantity",
        "unit_cost": "unit_cost",
    }
    default_ordering = ["ordered_date"]
    query_filters = {
        **item_location_filters(),
        "supplier": QueryFilter("supplier_id", parse_id_param),
        "proposal": QueryFilter("proposal_id", parse_id_param),
        "received": QueryFilter("received_date__isnull", parse_not_received),
        **date_range_filters("ordered_date"),
    }

    def get_queryset(self) -> Any:
        return Purchase.objects.select_related(
            "supplier", "item", "location", "supplier_part", "proposal"
        )


class StockRecordViewSet(HistoryViewSet):
    """`date_from` and `date_to` filter the count date (as_of_date)."""

    serializer_class = StockRecordSerializer
    search_fields = ["item__sku", "item__name", "location__code"]
    ordering_map = {
        "id": "id",
        "as_of_date": "as_of_date",
        "item_sku": "item__sku",
        "location_code": "location__code",
        "on_hand": "on_hand",
    }
    default_ordering = ["as_of_date"]
    query_filters = {
        **item_location_filters(),
        **date_range_filters("as_of_date"),
        "is_stockout": QueryFilter("is_stockout", parse_bool_param),
        "source": QueryFilter("source", choice_param(("count", "system"))),
    }

    def get_queryset(self) -> Any:
        return StockRecord.objects.select_related("item", "location")


class StockAdjustmentViewSet(HistoryViewSet):
    serializer_class = StockAdjustmentSerializer
    search_fields = ["item__sku", "item__name", "location__code", "note"]
    ordering_map = {
        "id": "id",
        "date": "date",
        "item_sku": "item__sku",
        "location_code": "location__code",
        "delta": "delta",
        "reason": "reason",
    }
    default_ordering = ["date"]
    query_filters = {
        **item_location_filters(),
        **date_range_filters("date"),
        "reason": QueryFilter(
            "reason", choice_param(("damage", "loss", "found", "correction", "other"))
        ),
    }

    def get_queryset(self) -> Any:
        return StockAdjustment.objects.select_related("item", "location")


class StockoutPeriodViewSet(HistoryViewSet):
    """`date_from` and `date_to` select periods that OVERLAP the range (inclusive): a period
    overlaps when its start is on or before date_to and it is still open or ends on or after
    date_from. A period that began earlier and still runs is therefore listed."""

    serializer_class = StockoutPeriodSerializer
    search_fields = ["item__sku", "item__name", "location__code"]
    ordering_map = {
        "id": "id",
        "start_date": "start_date",
        "end_date": "end_date",
        "item_sku": "item__sku",
        "location_code": "location__code",
    }
    default_ordering = ["start_date"]
    # Overlap semantics: date_from becomes "end >= from or open", date_to "start <= to".
    query_filters = {**item_location_filters()}
    extra_params = {DATE_FROM: parse_date_param, DATE_TO: parse_date_param}

    def filter_queryset(self, queryset: Any) -> Any:
        params = self.request.query_params
        if DATE_FROM in params:
            start = parse_date_param(DATE_FROM, params[DATE_FROM])
            queryset = queryset.filter(Q(end_date__isnull=True) | Q(end_date__gte=start))
        if DATE_TO in params:
            queryset = queryset.filter(start_date__lte=parse_date_param(DATE_TO, params[DATE_TO]))
        return super().filter_queryset(queryset)

    def get_queryset(self) -> Any:
        return StockoutPeriod.objects.select_related("item", "location")


class StockOverviewViewSet(ListMixin):
    """Active items with their latest stock count and their forecast in the last completed run, read
    only. The count is the one with the latest date (then the highest id), at any location;
    adjustments are not added to it.

    `tier` is 0 to 3, or `none` for items that failed before they had a tier or that the run did
    not cover. `forecast_status` is what needs attention, and an item can match several."""

    serializer_class = StockOverviewSerializer
    search_fields = ["sku", "name"]
    ordering_map = {"id": "id", "sku": "sku", "name": "name", "tier": "forecast_tier"}
    default_ordering = ["sku"]
    extra_params = {
        TIER: choice_param(summaries.TIER_CHOICES),
        FORECAST_STATUS: choice_param(summaries.FLAG_CHOICES),
    }

    @cached_property
    def run(self) -> ForecastRun | None:
        """One run for the filters and the rows, also if another ends during the request."""
        return latest_completed_run()

    def filter_queryset(self, queryset: Any) -> Any:
        params = self.request.query_params
        for name, apply in (
            (TIER, summaries.filter_tier),
            (FORECAST_STATUS, summaries.filter_flag),
        ):
            if name in params:
                choice = self.extra_params[name](name, params[name])
                queryset = apply(queryset, self.run, choice)
        return super().filter_queryset(queryset)

    def paginate_queryset(self, queryset: Any) -> Any:
        page = super().paginate_queryset(queryset)
        summaries.attach(page or [], self.run)
        return page

    def get_queryset(self) -> Any:
        latest = StockRecord.objects.filter(item=OuterRef("pk")).order_by("-as_of_date", "-id")
        items = summaries.with_tier(Item.objects.filter(is_active=True), self.run)
        return items.annotate(
            latest_on_hand=Subquery(latest.values("on_hand")[:1]),
            latest_count_date=Subquery(latest.values("as_of_date")[:1]),
        )
