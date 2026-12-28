"""Master data: locations, categories, items, suppliers and supplier parts (FR-B1, FR-B5).

All models are tenant-owned. Money is single-currency in the MVP (multi-currency is
phase 2), so there is deliberately no currency field. Every rule is enforced twice:
validators (full_clean paths) and DB CheckConstraints (every other write path).

Items, suppliers and supplier parts are soft-deletable by support only (tenants/soft_delete.py);
locations and categories are not.
"""

from __future__ import annotations

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from tenants.models import TenantOwnedModel
from tenants.soft_delete import LIVE, SoftDeletableModel

from .quantities import (
    QUANTITY_STEP,
    QuantityField,
    positive_quantity,
    positive_quantity_check,
)
from .units import ALL_CODES, NET_CONTENT_CODES, PACKAGING_CODES, choices_of

NET_CONTENT_MAX_DIGITS = 12
NET_CONTENT_DECIMAL_PLACES = 3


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


class Category(TenantOwnedModel):
    """A group of items that can have its own policy settings (FR-D2, policies/).

    Never deleted. An inactive category takes no new items; those it has keep its settings.
    """

    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="uniq_category_tenant_name",
                violation_error_code="unique",
                violation_error_message=_("A category with this name already exists."),
            ),
        ]

    def __str__(self) -> str:
        return self.name


def min_max_errors(
    min_stock: Decimal | None, max_stock: Decimal | None
) -> dict[str, ValidationError]:
    """What is wrong with this manual rule, by field. Empty when it is right or not set."""
    if (min_stock is None) != (max_stock is None):
        missing = "min_stock" if min_stock is None else "max_stock"
        return {
            missing: ValidationError(
                _("Set both the minimum and the maximum stock, or neither."),
                code="min_max_incomplete",
            )
        }
    if min_stock is not None and max_stock is not None and max_stock < min_stock:
        return {
            "max_stock": ValidationError(
                _("The maximum stock cannot be below the minimum."), code="max_below_min"
            )
        }
    return {}


class Item(SoftDeletableModel):
    """A stock-keeping unit.

    Three separate unit concepts (see catalog/units.py): `stock_unit` is how stock is counted and
    ordered; `net_content_*` is what ONE stock unit contains (5 lb in a bag of rice), both set or
    both empty; the supplier's pack lives on SupplierPart (`pack_size` and `pack_unit`).
    """

    sku = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    category = models.ForeignKey(
        Category, null=True, blank=True, on_delete=models.PROTECT, related_name="items"
    )
    stock_unit = models.CharField(max_length=20, choices=choices_of(ALL_CODES))
    net_content_quantity = models.DecimalField(
        max_digits=NET_CONTENT_MAX_DIGITS,
        decimal_places=NET_CONTENT_DECIMAL_PLACES,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    # NULL (not "") is the explicit "no net content" state, paired with a NULL quantity by the
    # both-or-neither CheckConstraint; the API shows null.
    net_content_unit = models.CharField(  # noqa: DJ001
        max_length=20, choices=choices_of(NET_CONTENT_CODES), null=True, blank=True
    )
    # The manual reorder rule, in stock units (FR-C5). Both or neither. It is used only while the
    # item is at tier 0; from tier 1 the forecast decides, and the rule stays here unused.
    min_stock = QuantityField(null=True, blank=True, validators=[MinValueValidator(QUANTITY_STEP)])
    max_stock = QuantityField(null=True, blank=True, validators=[MinValueValidator(QUANTITY_STEP)])
    is_active = models.BooleanField(default=True)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "sku"],
                condition=LIVE,
                name="uniq_item_tenant_sku",
                violation_error_code="unique",
                violation_error_message=_("An item with this SKU already exists."),
            ),
            models.CheckConstraint(
                condition=models.Q(stock_unit__in=ALL_CODES), name="item_stock_unit_valid"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(net_content_quantity__isnull=True, net_content_unit__isnull=True)
                    | models.Q(
                        net_content_quantity__isnull=False,
                        net_content_quantity__gt=0,
                        net_content_unit__isnull=False,
                        net_content_unit__in=NET_CONTENT_CODES,
                    )
                ),
                name="item_net_content_both_or_neither",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(min_stock__isnull=True, max_stock__isnull=True)
                    | models.Q(
                        positive_quantity_check("min_stock"),
                        positive_quantity_check("max_stock"),
                        min_stock__isnull=False,
                        max_stock__isnull=False,
                        max_stock__gte=models.F("min_stock"),
                    )
                ),
                name="item_min_max_valid",
            ),
        ]

    def clean(self) -> None:
        super().clean()
        if (self.net_content_quantity is None) != (self.net_content_unit is None):
            raise ValidationError(
                {
                    "net_content_quantity": _(
                        "Net content needs both a quantity and a unit, or neither."
                    ),
                    "net_content_unit": _(
                        "Net content needs both a quantity and a unit, or neither."
                    ),
                }
            )
        if errors := min_max_errors(self.min_stock, self.max_stock):
            raise ValidationError(errors)

    def __str__(self) -> str:
        return self.sku


class Supplier(SoftDeletableModel):
    name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "name"],
                condition=LIVE,
                name="uniq_supplier_tenant_name",
                violation_error_code="unique",
                violation_error_message=_("A supplier with this name already exists."),
            ),
        ]

    def __str__(self) -> str:
        return self.name


class SupplierPart(SoftDeletableModel):
    """What a supplier sells for an item: MOQ, pack, lead time and unit cost.

    `moq` and `pack_size` count STOCK UNITS of the item; `pack_unit` says what the supplier packs
    them in: pack_size 10 with pack_unit box means "10 stock units per box". Both are decimal
    quantities above zero (catalog/quantities.py).
    """

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="parts")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="supplier_parts")
    moq = positive_quantity(default=Decimal("1.000"))
    pack_size = positive_quantity(default=Decimal("1.000"))
    pack_unit = models.CharField(max_length=20, choices=choices_of(PACKAGING_CODES))
    lead_time_days = models.PositiveIntegerField(validators=[MinValueValidator(0)])
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=4, validators=[MinValueValidator(Decimal("0"))]
    )
    is_active = models.BooleanField(default=True)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "supplier", "item"],
                condition=LIVE,
                name="uniq_supplierpart_tenant_supplier_item",
                violation_error_code="unique",
                violation_error_message=_("This supplier already has a part for this item."),
            ),
            models.CheckConstraint(
                condition=positive_quantity_check("moq"), name="supplierpart_moq_positive"
            ),
            models.CheckConstraint(
                condition=positive_quantity_check("pack_size"),
                name="supplierpart_pack_size_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(pack_unit__in=PACKAGING_CODES),
                name="supplierpart_pack_unit_packaging",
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
