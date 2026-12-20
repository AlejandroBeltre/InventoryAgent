"""Master data: locations, items, suppliers and supplier parts (FR-B1, FR-B5).

All models are tenant-owned. Money is single-currency in the MVP (multi-currency is
phase 2), so there is deliberately no currency field. Every rule is enforced twice:
validators (full_clean paths) and DB CheckConstraints (every other write path).
"""

from __future__ import annotations

from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from tenants.models import TenantOwnedModel


class Location(TenantOwnedModel):
    """A stock location. The MVP runs with exactly one default location per tenant."""

    code = models.CharField(max_length=50)
    name = models.CharField(max_length=200)
    is_default = models.BooleanField(default=False)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_location_tenant_code"),
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(is_default=True),
                name="uniq_location_one_default_per_tenant",
            ),
        ]

    def __str__(self) -> str:
        return self.code


class Item(TenantOwnedModel):
    """A stock-keeping unit."""

    sku = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    unit_of_measure = models.CharField(max_length=20)
    pack_size = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    is_active = models.BooleanField(default=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "sku"], name="uniq_item_tenant_sku"),
            models.CheckConstraint(
                condition=models.Q(pack_size__gte=1), name="item_pack_size_gte_1"
            ),
        ]

    def __str__(self) -> str:
        return self.sku


class Supplier(TenantOwnedModel):
    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="uniq_supplier_tenant_name"),
        ]

    def __str__(self) -> str:
        return self.name


class SupplierPart(TenantOwnedModel):
    """What a supplier sells for an item: MOQ, pack size, lead time and unit cost."""

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="parts")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="supplier_parts")
    moq = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    pack_size = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    lead_time_days = models.PositiveIntegerField(validators=[MinValueValidator(0)])
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=4, validators=[MinValueValidator(Decimal("0"))]
    )

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "supplier", "item"], name="uniq_supplierpart_tenant_supplier_item"
            ),
            models.CheckConstraint(condition=models.Q(moq__gte=1), name="supplierpart_moq_gte_1"),
            models.CheckConstraint(
                condition=models.Q(pack_size__gte=1), name="supplierpart_pack_size_gte_1"
            ),
            models.CheckConstraint(
                condition=models.Q(lead_time_days__gte=0), name="supplierpart_lead_time_gte_0"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__gte=0), name="supplierpart_unit_cost_gte_0"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.supplier_id}:{self.item_id}"
