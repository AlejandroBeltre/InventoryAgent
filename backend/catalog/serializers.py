"""Serializers for items, suppliers, supplier parts and locations (FR-B1, FR-B5).

Rules are the model rules (pack size and MOQ >= 1, lead time >= 0, unit cost a non-negative
Decimal), checked here for a clean 400 and again by the model validators and the database
CheckConstraints. Nothing is corrected silently: text is not trimmed, JSON floats are refused for
money, booleans and integers must have the right JSON type, unknown fields are refused. A related
id of another tenant is indistinguishable from an id that does not exist.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail
from rest_framework.fields import empty
from tenants.models import TenantOwnedModel

from .models import Item, Location, Supplier, SupplierPart

INT_MAX = 2_147_483_647  # PositiveIntegerField range on PostgreSQL
UNIT_COST_MAX_DIGITS = 14
UNIT_COST_DECIMAL_PLACES = 4


def _error(message: Any, code: str) -> ErrorDetail:
    return ErrorDetail(str(message), code=code)


# ---- strict field types ---------------------------------------------------------------------


class StrictCharField(serializers.CharField):
    """Text exactly as sent. Leading or trailing whitespace is refused, not trimmed."""

    default_error_messages = {"whitespace": _("Leading or trailing spaces are not allowed.")}

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("trim_whitespace", False)
        super().__init__(**kwargs)

    def run_validation(self, data: Any = empty) -> Any:
        value = super().run_validation(data)
        if isinstance(value, str) and value != value.strip():
            self.fail("whitespace")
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
    """Money as a decimal string (or an integer). A JSON float is refused: no binary rounding."""

    default_error_messages = {
        "float_not_allowed": _('Send decimal numbers as strings, for example "12.50".'),
    }

    def to_internal_value(self, data: Any) -> Decimal:
        if isinstance(data, bool | float):
            self.fail("float_not_allowed")
        return super().to_internal_value(data)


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


# ---- item ------------------------------------------------------------------------------------


class ItemSerializer(StrictFieldsSerializer):
    sku = StrictCharField(max_length=100)
    name = StrictCharField(max_length=200)
    unit_of_measure = StrictCharField(max_length=20)
    pack_size = StrictIntegerField(min_value=1, max_value=INT_MAX, required=False)
    is_active = StrictBooleanField(required=False)

    class Meta:
        model = Item
        fields = ["id", "sku", "name", "unit_of_measure", "pack_size", "is_active"]
        read_only_fields = ["id"]

    def validate_sku(self, value: str) -> str:
        taken = Item.objects.filter(sku=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(_("An item with this SKU already exists."), "unique")
        return value


# ---- supplier --------------------------------------------------------------------------------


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
    moq = StrictIntegerField(min_value=1, max_value=INT_MAX, required=False)
    pack_size = StrictIntegerField(min_value=1, max_value=INT_MAX, required=False)
    lead_time_days = StrictIntegerField(min_value=0, max_value=INT_MAX)
    unit_cost = StrictDecimalField(
        max_digits=UNIT_COST_MAX_DIGITS,
        decimal_places=UNIT_COST_DECIMAL_PLACES,
        min_value=Decimal("0"),
    )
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
            "moq",
            "pack_size",
            "lead_time_days",
            "unit_cost",
        ]
        read_only_fields = ["id"]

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


# ---- location (read only) ---------------------------------------------------------------------


class LocationSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    class Meta:
        model = Location
        fields = ["id", "code", "name", "is_default"]
        read_only_fields = fields
