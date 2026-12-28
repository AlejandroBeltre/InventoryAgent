"""Serializers for categories, items, suppliers, supplier parts and locations (FR-B1, FR-B5).

Units come from the controlled list in units.py (codes, case-sensitive). Rules are the model
rules (pack size and MOQ above zero with at most 3 decimals, lead time >= 0, unit cost a
non-negative Decimal, net content both or neither), checked here for a clean 400 and again by the
model validators and the database CheckConstraints. Nothing is corrected silently: text is not
trimmed, JSON floats are refused for money and quantities, booleans and integers must have the
right JSON type, unknown fields are refused. A related id of another tenant is indistinguishable
from an id that does not exist.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _
from forecasts.serializers import ItemForecastSerializer
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail
from rest_framework.fields import empty
from tenants.models import TenantOwnedModel

from .models import (
    NET_CONTENT_DECIMAL_PLACES,
    NET_CONTENT_MAX_DIGITS,
    Category,
    Item,
    Location,
    Supplier,
    SupplierPart,
    min_max_errors,
)
from .quantities import QUANTITY_DECIMAL_PLACES, QUANTITY_MAX_DIGITS, QUANTITY_STEP
from .services import check_category_active, check_part_parents_active
from .units import (
    ALL_CODES,
    NET_CONTENT_CODES,
    PACKAGING_CODES,
    net_content_label,
)
from .units import pack_label as render_pack_label

# Unicode bidirectional marks, embeddings, overrides and isolates (they can reorder what a
# person reads on screen or in an export). Category Cc (C0 and C1 controls) is refused too.
BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
# Characters that show nothing (R-V4, S2-03 review): two different SKUs would look the same.
# Unicode format characters (Cf: zero-width space and joiners, BOM, soft hyphen), line and
# paragraph separators, variation selectors, and the letters and symbols that are drawn blank.
INVISIBLE_CATEGORIES = frozenset({"Cf", "Zl", "Zp"})
BLANK_CHARACTERS = frozenset("\u034f\u115f\u1160\u2800\u3164\uffa0") | {
    chr(code)
    for block in (range(0x180B, 0x1810), range(0xFE00, 0xFE10), range(0xE0100, 0xE01F0))
    for code in block
}
MAX_DECIMAL_DIGITS = 40


def _is_plain_decimal(text: str) -> bool:
    """-?digits(.digits)? in ASCII digits only, each part at most 40 long."""
    whole, dot, fraction = text.removeprefix("-").partition(".")
    parts = (whole, fraction) if dot else (whole,)
    return all(
        part.isascii() and part.isdigit() and len(part) <= MAX_DECIMAL_DIGITS for part in parts
    )


INT_MAX = 2_147_483_647  # PositiveIntegerField range on PostgreSQL
UNIT_COST_MAX_DIGITS = 14
UNIT_COST_DECIMAL_PLACES = 4


def _error(message: Any, code: str) -> ErrorDetail:
    return ErrorDetail(str(message), code=code)


# ---- strict field types ---------------------------------------------------------------------


class StrictCharField(serializers.CharField):
    """Text exactly as sent. Leading or trailing whitespace is refused, not trimmed."""

    default_error_messages = {
        "whitespace": _("Leading or trailing spaces are not allowed."),
        "invalid_type": _("A text value is required."),
        "control_characters": _("Control and direction-override characters are not allowed."),
        "invisible_characters": _("Invisible characters are not allowed."),
    }

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("trim_whitespace", False)
        super().__init__(**kwargs)

    def to_internal_value(self, data: Any) -> str:
        # DRF's CharField turns 123 and 1.50 into "123" and "1.5": that is a silent change.
        if not isinstance(data, str):
            self.fail("invalid_type")
        return super().to_internal_value(data)

    def run_validation(self, data: Any = empty) -> Any:
        value = super().run_validation(data)
        if isinstance(value, str):
            if value != value.strip():
                self.fail("whitespace")
            if any(unicodedata.category(ch) == "Cc" or ch in BIDI_CONTROLS for ch in value):
                self.fail("control_characters")
            if any(
                unicodedata.category(ch) in INVISIBLE_CATEGORIES or ch in BLANK_CHARACTERS
                for ch in value
            ):
                self.fail("invisible_characters")
        return value


class StrictIntegerField(serializers.IntegerField):
    """A JSON integer. Strings, floats (even 5.0) and booleans are refused."""

    default_error_messages = {"invalid": _("A whole number is required.")}

    def to_internal_value(self, data: Any) -> int:
        if isinstance(data, bool) or not isinstance(data, int):
            self.fail("invalid")
        return super().to_internal_value(data)


class StrictBooleanField(serializers.BooleanField):
    """A JSON true or false. "yes", "1" and 0 are refused."""

    default_error_messages = {"invalid": _("Must be true or false.")}

    def to_internal_value(self, data: Any) -> bool:
        if not isinstance(data, bool):
            self.fail("invalid")
        return data


class StrictDecimalField(serializers.DecimalField):
    """Money or a quantity as a decimal string (or an integer). A JSON float is refused: no
    binary rounding."""

    default_error_messages = {
        "float_not_allowed": _('Send decimal numbers as strings, for example "12.50".'),
        "negative_zero": _("Negative zero is not allowed."),
    }

    def to_internal_value(self, data: Any) -> Decimal:
        if isinstance(data, bool | float):
            self.fail("float_not_allowed")
        if isinstance(data, str):
            # Plain digits with an optional minus and decimal point: no spaces, no plus sign,
            # no exponent, no NaN or Infinity, bounded length.
            if not _is_plain_decimal(data):
                self.fail("invalid")
            if data.startswith("-") and not data.strip("-0."):
                self.fail("negative_zero")
        return super().to_internal_value(data)


class StrictQuantityField(StrictDecimalField):
    """A stock quantity: at most 3 decimals, refused (never rounded) beyond that. By default it
    must be above zero; pass `min_value` to change that (None for a signed quantity)."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("min_value", QUANTITY_STEP)
        super().__init__(
            max_digits=QUANTITY_MAX_DIGITS, decimal_places=QUANTITY_DECIMAL_PLACES, **kwargs
        )


class UnitCodeField(serializers.Field):  # type: ignore[type-arg]
    """One code of the controlled unit list, exactly as written (lowercase, case-sensitive).

    Anything else is refused with the code `invalid_choice`; the message lists the valid codes
    and does not echo what was sent.
    """

    default_error_messages = {"invalid_type": _("A text value is required.")}

    def __init__(self, codes: tuple[str, ...], **kwargs: Any) -> None:
        self.codes = codes
        super().__init__(**kwargs)

    def to_internal_value(self, data: Any) -> str:
        if not isinstance(data, str):
            self.fail("invalid_type")
        if data not in self.codes:
            raise serializers.ValidationError(
                _error(
                    _("This is not an allowed unit. Allowed codes: %(codes)s.")
                    % {"codes": ", ".join(self.codes)},
                    "invalid_choice",
                )
            )
        return data

    def to_representation(self, value: Any) -> str:
        return str(value)


class TenantRelatedField(serializers.PrimaryKeyRelatedField):  # type: ignore[type-arg]
    """A foreign key whose choices are the CURRENT tenant's rows only.

    The queryset is built per request (the default manager is tenant-scoped), never at import
    time. Another tenant's id and an id that does not exist give the same error and message,
    and the message does not echo the id.
    """

    default_error_messages = {
        "does_not_exist": _("The selected object does not exist."),
    }

    def __init__(self, model: type[TenantOwnedModel], **kwargs: Any) -> None:
        self._related_model = model
        super().__init__(**kwargs)

    def get_queryset(self) -> Any:
        return self._related_model.objects.all()

    def to_internal_value(self, data: Any) -> Any:
        # Exactly a JSON integer. A float, a numeric string or a boolean is refused with the
        # same error as an id that does not exist.
        if isinstance(data, bool) or not isinstance(data, int):
            self.fail("does_not_exist")
        return super().to_internal_value(data)

    def use_pk_only_optimization(self) -> bool:
        return False


class StrictFieldsSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    """Refuses a body key that is not a field (a typo, or `tenant`). Read-only fields echoed
    back by a client (`id`, names) are accepted and ignored, as DRF does."""

    def to_internal_value(self, data: Any) -> Any:
        if isinstance(data, Mapping):
            unknown = sorted(str(k) for k in data if k not in self.fields)
            if unknown:
                raise serializers.ValidationError(
                    {k: [_error(_("Unknown field."), "unknown_field")] for k in unknown}
                )
        return super().to_internal_value(data)


# ---- category --------------------------------------------------------------------------------


class CategorySerializer(StrictFieldsSerializer):
    name = StrictCharField(max_length=200)
    is_active = StrictBooleanField(required=False)

    class Meta:
        model = Category
        fields = ["id", "name", "is_active"]
        read_only_fields = ["id"]

    def validate_name(self, value: str) -> str:
        taken = Category.objects.filter(name=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(
                _("A category with this name already exists."), "unique"
            )
        return value


# ---- item ------------------------------------------------------------------------------------


class ItemSerializer(StrictFieldsSerializer):
    sku = StrictCharField(max_length=100)
    name = StrictCharField(max_length=200)
    category = TenantRelatedField(model=Category, required=False, allow_null=True)
    category_name = serializers.CharField(source="category.name", read_only=True, allow_null=True)
    stock_unit = UnitCodeField(codes=ALL_CODES)
    net_content_quantity = StrictDecimalField(
        max_digits=NET_CONTENT_MAX_DIGITS,
        decimal_places=NET_CONTENT_DECIMAL_PLACES,
        min_value=Decimal("0.001"),
        required=False,
        allow_null=True,
    )
    net_content_unit = UnitCodeField(codes=NET_CONTENT_CODES, required=False, allow_null=True)
    net_content_label = serializers.SerializerMethodField()
    min_stock = StrictQuantityField(
        required=False,
        allow_null=True,
        help_text="Manual rule, in stock units: order when stock is below this. Used only while "
        "the item is at tier 0. Set it together with max_stock; null in both removes the rule.",
    )
    max_stock = StrictQuantityField(
        required=False,
        allow_null=True,
        help_text="Manual rule, in stock units: the level that an order fills up to. At least "
        "min_stock.",
    )
    is_active = StrictBooleanField(required=False)

    class Meta:
        model = Item
        fields = [
            "id",
            "sku",
            "name",
            "category",
            "category_name",
            "stock_unit",
            "net_content_quantity",
            "net_content_unit",
            "net_content_label",
            "min_stock",
            "max_stock",
            "is_active",
        ]
        read_only_fields = ["id"]

    def create(self, validated_data: dict[str, Any]) -> Item:
        self._check_category(validated_data.get("category"))
        item: Item = super().create(validated_data)
        return item

    def update(self, instance: Item, validated_data: dict[str, Any]) -> Item:
        category = validated_data.get("category")
        if category is not None and category.pk != instance.category_id:
            self._check_category(category)
        item: Item = super().update(instance, validated_data)
        return item

    @staticmethod
    def _check_category(category: Category | None) -> None:
        if category is None:
            return
        try:
            check_category_active(category.pk)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(serializers.as_serializer_error(exc)) from None

    def get_net_content_label(self, obj: Item) -> str | None:
        if obj.net_content_quantity is None or obj.net_content_unit is None:
            return None
        return net_content_label(obj.net_content_quantity, obj.net_content_unit)

    def validate_sku(self, value: str) -> str:
        taken = Item.objects.filter(sku=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(_("An item with this SKU already exists."), "unique")
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # Both or neither, judged on the values the row will have after this request.
        names = ("net_content_quantity", "net_content_unit")
        quantity = attrs.get("net_content_quantity")
        unit = attrs.get("net_content_unit")
        if self.instance is not None:
            if "net_content_quantity" not in attrs:
                quantity = self.instance.net_content_quantity
            if "net_content_unit" not in attrs:
                unit = self.instance.net_content_unit
        if (quantity is None) != (unit is None):
            raise serializers.ValidationError(
                {
                    name: [
                        _error(
                            _("Net content needs both a quantity and a unit, or neither."),
                            "net_content_incomplete",
                        )
                    ]
                    for name in names
                }
            )
        # The row is locked during an update, so the stored half of the rule cannot change here.
        item = self.instance or Item()
        errors = min_max_errors(
            attrs.get("min_stock", item.min_stock), attrs.get("max_stock", item.max_stock)
        )
        if errors:
            raise serializers.ValidationError(
                serializers.as_serializer_error(DjangoValidationError(errors))
            )
        return attrs


# ---- supplier --------------------------------------------------------------------------------


class ItemRowSerializer(ItemSerializer):
    """A row of the item list. The forecast is no part of an item, so only the list shows it."""

    forecast = ItemForecastSerializer(
        source="run_forecast",
        allow_null=True,
        read_only=True,
        help_text="From the last completed run; null when that run did not cover the item.",
    )

    class Meta(ItemSerializer.Meta):
        fields = [*ItemSerializer.Meta.fields, "forecast"]


class SupplierSerializer(StrictFieldsSerializer):
    name = StrictCharField(max_length=200)
    is_active = StrictBooleanField(required=False)

    class Meta:
        model = Supplier
        fields = ["id", "name", "is_active"]
        read_only_fields = ["id"]

    def validate_name(self, value: str) -> str:
        taken = Supplier.objects.filter(name=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(
                _("A supplier with this name already exists."), "unique"
            )
        return value


# ---- supplier part ---------------------------------------------------------------------------


class SupplierPartSerializer(StrictFieldsSerializer):
    supplier = TenantRelatedField(model=Supplier)
    item = TenantRelatedField(model=Item)
    moq = StrictQuantityField(required=False, help_text="Above zero, in stock units.")
    pack_size = StrictQuantityField(required=False, help_text="Above zero, in stock units.")
    pack_unit = UnitCodeField(codes=PACKAGING_CODES)
    lead_time_days = StrictIntegerField(min_value=0, max_value=INT_MAX)
    unit_cost = StrictDecimalField(
        max_digits=UNIT_COST_MAX_DIGITS,
        decimal_places=UNIT_COST_DECIMAL_PLACES,
        min_value=Decimal("0"),
    )
    is_active = StrictBooleanField(required=False)
    pack_label = serializers.SerializerMethodField()
    item_stock_unit = serializers.CharField(source="item.stock_unit", read_only=True)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    item_sku = serializers.CharField(source="item.sku", read_only=True)
    item_name = serializers.CharField(source="item.name", read_only=True)

    class Meta:
        model = SupplierPart
        fields = [
            "id",
            "supplier",
            "supplier_name",
            "item",
            "item_sku",
            "item_name",
            "item_stock_unit",
            "moq",
            "pack_size",
            "pack_unit",
            "pack_label",
            "lead_time_days",
            "unit_cost",
            "is_active",
        ]
        read_only_fields = ["id"]

    def create(self, validated_data: dict[str, Any]) -> SupplierPart:
        try:
            check_part_parents_active(
                validated_data["item"].pk, validated_data["supplier"].pk, reactivating=False
            )
        except DjangoValidationError as exc:
            raise serializers.ValidationError(serializers.as_serializer_error(exc)) from None
        part: SupplierPart = super().create(validated_data)
        return part

    def update(self, instance: SupplierPart, validated_data: dict[str, Any]) -> SupplierPart:
        if validated_data.get("is_active") is True and not instance.is_active:
            try:
                check_part_parents_active(instance.item_id, instance.supplier_id, reactivating=True)
            except DjangoValidationError as exc:
                raise serializers.ValidationError(serializers.as_serializer_error(exc)) from None
        part: SupplierPart = super().update(instance, validated_data)
        return part

    def get_pack_label(self, obj: SupplierPart) -> str:
        return render_pack_label(obj.pack_size, obj.item.stock_unit, obj.pack_unit)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if self.instance is None:
            if SupplierPart.objects.filter(supplier=attrs["supplier"], item=attrs["item"]).exists():
                raise serializers.ValidationError(
                    _("This supplier already has a part for this item."), "unique"
                )
            return attrs
        # The supplier and the item of an existing part never change: purchases and the audit
        # trail refer to the pair. Create a new part instead.
        current = {"supplier": self.instance.supplier_id, "item": self.instance.item_id}
        errors: dict[str, Any] = {
            name: [_error(_("This field cannot be changed after creation."), "immutable")]
            for name, pk in current.items()
            if name in attrs and attrs[name].pk != pk
        }
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


# ---- units (read only reference data) ---------------------------------------------------------


class UnitSerializer(serializers.Serializer):  # type: ignore[type-arg]
    """One unit of the controlled list, named in the request language."""

    code = serializers.CharField(help_text="Stable lowercase code, as stored and accepted.")
    kind = serializers.CharField(help_text="weight, volume, count or packaging.")
    name = serializers.CharField()
    name_plural = serializers.CharField()
    abbreviation = serializers.CharField()


class UnitListSerializer(serializers.Serializer):  # type: ignore[type-arg]
    results = UnitSerializer(many=True)


# ---- location (read only) ---------------------------------------------------------------------


class LocationSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    class Meta:
        model = Location
        fields = ["id", "code", "name", "is_default"]
        read_only_fields = fields
