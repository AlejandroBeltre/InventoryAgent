"""History: sales, purchases, stock counts, stock adjustments, stockout periods.

FR-B2, FR-B4, FR-B5. All models are tenant-owned and every record carries a Location. All are
soft-deletable, by support only (tenants/soft_delete.py).
Every quantity is an exact decimal with at most 3 decimal places, whatever the item's stock unit
(owner decision 2026-12-23; see catalog/quantities.py). Each rule is enforced twice: validators for
full_clean paths and DB CheckConstraints for every other write path.

Stockout design (FR-B4): a StockRecord carries an `is_stockout` flag (a point-in-time
observation) and StockoutPeriod records an explicit start/end range (end null = still
out). Neither is inferred here. The engine (S2-06) derives periods from on_hand == 0
and lets these recorded values override the derived ones, so zero sales inside a
stockout are not read as zero demand.

Indexes (S2-23): `*_series_idx` serves one item at one location over time. `*_date_idx` is
(tenant, date, id), the filter and the order of a list with only a date range, so such a list
reads its page from the index in either direction instead of scanning and sorting the table.
Stockout lists filter by overlap, so `date_from` tests end_date and is not a range on that index:
the page still comes in index order, but older closed periods are read and skipped.
"""

from __future__ import annotations

from decimal import Decimal

from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.quantities import (
    QUANTITY_MAX,
    QuantityField,
    positive_quantity,
    positive_quantity_check,
)
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from tenants.soft_delete import LIVE, SoftDeletableModel


class Sale(SoftDeletableModel):
    """Units of an item sold at a location on a date. Several rows per day are allowed."""

    date = models.DateField()
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="sales")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="sales")
    quantity = positive_quantity()
    unit_price = models.DecimalField(
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        max_digits=14,
        decimal_places=4,
    )

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=positive_quantity_check("quantity"), name="sale_quantity_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__isnull=True) | models.Q(unit_price__gte=0),
                name="sale_unit_price_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "item", "location", "date"], name="sale_series_idx"),
            models.Index(fields=["tenant", "date", "id"], name="sale_date_idx"),
        ]
        ordering = ["date", "id"]


class Purchase(SoftDeletableModel):
    """A purchase line: ordered on one date, received (nullable until then) on another."""

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchases")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="purchases")
    supplier_part = models.ForeignKey(
        SupplierPart, null=True, blank=True, on_delete=models.PROTECT, related_name="purchases"
    )
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="purchases")
    # The purchase order made here that this purchase records, when a person named it (S5-08).
    proposal = models.ForeignKey(
        "proposals.Proposal",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="purchases",
    )
    ordered_date = models.DateField()
    received_date = models.DateField(null=True, blank=True)
    quantity = positive_quantity()
    unit_cost = models.DecimalField(
        validators=[MinValueValidator(Decimal("0"))], max_digits=14, decimal_places=4
    )

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=positive_quantity_check("quantity"), name="purchase_quantity_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0), name="purchase_unit_cost_gte_0"
            ),
            models.CheckConstraint(
                condition=models.Q(received_date__isnull=True)
                | models.Q(received_date__gte=models.F("ordered_date")),
                name="purchase_received_gte_ordered",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "ordered_date"], name="purchase_series_idx"
            ),
            models.Index(fields=["tenant", "ordered_date", "id"], name="purchase_date_idx"),
        ]
        ordering = ["ordered_date", "id"]

    def clean(self) -> None:
        super().clean()
        part = self.supplier_part
        if part is not None and (
            part.supplier_id != self.supplier_id or part.item_id != self.item_id
        ):
            raise ValidationError(
                {"supplier_part": "Supplier part must match the purchase supplier and item."}
            )


STOCKOUT_WITH_STOCK = _("A count above 0 cannot be marked as out of stock.")


class StockRecord(SoftDeletableModel):
    """An observed on-hand level (a count) at a location as of a date. Never negative, and zero
    when it is flagged as a stockout (S2-39)."""

    class Source(models.TextChoices):
        COUNT = "count", "Count"
        SYSTEM = "system", "System snapshot"

    as_of_date = models.DateField()
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="stock_records")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="stock_records")
    on_hand = QuantityField(validators=[MinValueValidator(Decimal("0"))])
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.COUNT)
    is_stockout = models.BooleanField(default=False)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "item", "location", "as_of_date"],
                condition=LIVE,
                name="uniq_stockrecord_tenant_item_location_date",
                violation_error_code="unique",
                violation_error_message=_(
                    "A stock count for this item, location and date already exists."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(on_hand__gte=0, on_hand__lte=QUANTITY_MAX),
                name="stockrecord_on_hand_range",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["count", "system"]), name="stockrecord_source_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(is_stockout=False) | models.Q(on_hand=0),
                name="stockrecord_stockout_has_no_stock",
                violation_error_code="stockout_with_stock",
                violation_error_message=STOCKOUT_WITH_STOCK,
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "as_of_date"], name="stockrecord_series_idx"
            ),
            models.Index(fields=["tenant", "as_of_date", "id"], name="stockrecord_date_idx"),
        ]
        ordering = ["as_of_date", "id"]


class StockAdjustment(SoftDeletableModel):
    """A signed change to stock (write-off, found stock, correction). Delta is never zero.

    Kept apart from StockRecord so a negative number can never be mistaken for an
    on-hand level.
    """

    class Reason(models.TextChoices):
        DAMAGE = "damage", "Damage"
        LOSS = "loss", "Loss"
        FOUND = "found", "Found"
        CORRECTION = "correction", "Correction"
        OTHER = "other", "Other"

    date = models.DateField()
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="stock_adjustments")
    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, related_name="stock_adjustments"
    )
    delta = QuantityField()
    reason = models.CharField(max_length=12, choices=Reason.choices)
    note = models.CharField(max_length=500, blank=True)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(delta=0)
                & models.Q(delta__gte=-QUANTITY_MAX, delta__lte=QUANTITY_MAX),
                name="stockadjustment_delta_nonzero",
            ),
            models.CheckConstraint(
                condition=models.Q(reason__in=["damage", "loss", "found", "correction", "other"]),
                name="stockadjustment_reason_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "date"], name="stockadjustment_series_idx"
            ),
            models.Index(fields=["tenant", "date", "id"], name="stockadjustment_date_idx"),
        ]
        ordering = ["date", "id"]

    def clean(self) -> None:
        super().clean()
        if self.delta == 0:
            raise ValidationError(
                {"delta": "An adjustment must change stock by a non-zero amount."}
            )


class StockoutPeriod(SoftDeletableModel):
    """An explicit stockout range, inclusive. end_date null means still out of stock."""

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="stockout_periods")
    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, related_name="stockout_periods"
    )
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "item", "location", "start_date"],
                condition=LIVE,
                name="uniq_stockoutperiod_tenant_item_location_start",
                violation_error_code="unique",
                violation_error_message=_(
                    "A stockout period for this item, location and start date already exists."
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True)
                | models.Q(end_date__gte=models.F("start_date")),
                name="stockoutperiod_end_gte_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "start_date"], name="stockout_series_idx"
            ),
            models.Index(fields=["tenant", "start_date", "id"], name="stockout_start_date_idx"),
        ]
        ordering = ["start_date", "id"]
