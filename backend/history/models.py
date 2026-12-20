"""History: sales, purchases, stock counts, stock adjustments, stockout periods.

FR-B2, FR-B4, FR-B5. All models are tenant-owned and every record carries a Location.
Quantities are whole units (PositiveIntegerField / IntegerField); see the PR for the
integer-versus-decimal decision. Each rule is enforced twice: validators for
full_clean paths and DB CheckConstraints for every other write path.

Stockout design (FR-B4): a StockRecord carries an `is_stockout` flag (a point-in-time
observation) and StockoutPeriod records an explicit start/end range (end null = still
out). Neither is inferred here. The engine (S2-06) derives periods from on_hand == 0
and lets these recorded values override the derived ones, so zero sales inside a
stockout are not read as zero demand.
"""

from __future__ import annotations

from decimal import Decimal

from catalog.models import Item, Location, Supplier, SupplierPart
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from tenants.models import TenantOwnedModel


class Sale(TenantOwnedModel):
    """Units of an item sold at a location on a date. Several rows per day are allowed."""

    date = models.DateField()
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="sales")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="sales")
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        max_digits=14,
        decimal_places=4,
    )

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gte=1), name="sale_quantity_gte_1"),
            models.CheckConstraint(
                condition=models.Q(unit_price__isnull=True) | models.Q(unit_price__gte=0),
                name="sale_unit_price_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "item", "location", "date"], name="sale_series_idx")
        ]
        ordering = ["date", "id"]


class Purchase(TenantOwnedModel):
    """A purchase line: ordered on one date, received (nullable until then) on another."""

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchases")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="purchases")
    supplier_part = models.ForeignKey(
        SupplierPart, null=True, blank=True, on_delete=models.PROTECT, related_name="purchases"
    )
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="purchases")
    ordered_date = models.DateField()
    received_date = models.DateField(null=True, blank=True)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_cost = models.DecimalField(
        validators=[MinValueValidator(Decimal("0"))], max_digits=14, decimal_places=4
    )

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="purchase_quantity_gte_1"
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
            )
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


class StockRecord(TenantOwnedModel):
    """An observed on-hand level (a count) at a location as of a date. Never negative."""

    class Source(models.TextChoices):
        COUNT = "count", "Count"
        SYSTEM = "system", "System snapshot"

    as_of_date = models.DateField()
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="stock_records")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="stock_records")
    on_hand = models.PositiveIntegerField()
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.COUNT)
    is_stockout = models.BooleanField(default=False)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "item", "location", "as_of_date"],
                name="uniq_stockrecord_tenant_item_location_date",
            ),
            models.CheckConstraint(
                condition=models.Q(on_hand__gte=0), name="stockrecord_on_hand_gte_0"
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["count", "system"]), name="stockrecord_source_valid"
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "as_of_date"], name="stockrecord_series_idx"
            )
        ]
        ordering = ["as_of_date", "id"]


class StockAdjustment(TenantOwnedModel):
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
    delta = models.IntegerField()
    reason = models.CharField(max_length=12, choices=Reason.choices)
    note = models.CharField(max_length=500, blank=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.CheckConstraint(condition=~models.Q(delta=0), name="stockadjustment_delta_ne_0"),
            models.CheckConstraint(
                condition=models.Q(reason__in=["damage", "loss", "found", "correction", "other"]),
                name="stockadjustment_reason_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "item", "location", "date"], name="stockadjustment_series_idx"
            )
        ]
        ordering = ["date", "id"]

    def clean(self) -> None:
        super().clean()
        if self.delta == 0:
            raise ValidationError(
                {"delta": "An adjustment must change stock by a non-zero amount."}
            )


class StockoutPeriod(TenantOwnedModel):
    """An explicit stockout range, inclusive. end_date null means still out of stock."""

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="stockout_periods")
    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, related_name="stockout_periods"
    )
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "item", "location", "start_date"],
                name="uniq_stockoutperiod_tenant_item_location_start",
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
            )
        ]
        ordering = ["start_date", "id"]
