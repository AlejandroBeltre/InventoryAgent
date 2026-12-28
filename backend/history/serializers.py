"""Serializers for sales, purchases, stock counts, adjustments and stockout periods (FR-B2, FR-B4,
FR-B5).

The rules are the model rules (see history.models), checked here for a clean 400 and again by
`history.services.create_record` / `validate_record` (model validators, `clean()`, CheckConstraints,
uniqueness), which the import engine shares. Nothing is corrected silently: strict JSON types for
every field (reusing the S2-03 strict fields), money and quantities as decimal strings, dates as ISO
`YYYY-MM-DD` only, related ids exact JSON integers, an id of another tenant indistinguishable from
an id that does not exist.

Location rule (FR-B5): on create (and on a full PUT) the body names a `location` id OR sets
`use_default_location` to the JSON value true. A body with neither is a 400 `location_required`:
the default is never applied without being asked for.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.quantities import QUANTITY_DECIMAL_PLACES, QUANTITY_MAX_DIGITS
from catalog.serializers import (
    StrictBooleanField,
    StrictCharField,
    StrictDecimalField,
    StrictFieldsSerializer,
    StrictQuantityField,
    TenantRelatedField,
)
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from forecasts.serializers import ItemForecastSerializer
from proposals.models import Proposal
from proposals.positions import can_be_recorded, can_be_recorded_on
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail

from .models import (
    STOCKOUT_WITH_STOCK,
    Purchase,
    Sale,
    StockAdjustment,
    StockoutPeriod,
    StockRecord,
)
from .services import (
    DefaultLocationMissing,
    LocationRuleError,
    check_purchase_references,
    create_record,
    resolve_location,
    validate_record,
)
from .validation import (
    MAX_FUTURE_DAYS,
    MIN_HISTORY_DATE,
    PAST_EVENT_FUTURE_DAYS,
    in_history_range,
    max_history_date,
    parse_iso_date,
)

UNIT_MAX_DIGITS = 14
UNIT_DECIMAL_PLACES = 4
NOTE_MAX_LENGTH = 500


def _error(message: Any, code: str) -> ErrorDetail:
    return ErrorDetail(str(message), code=code)


def _fail(field: str, message: Any, code: str) -> serializers.ValidationError:
    return serializers.ValidationError({field: [_error(message, code)]})


# ---- strict field types ---------------------------------------------------------------------


class StrictDateField(serializers.Field):  # type: ignore[type-arg]
    """An ISO date `YYYY-MM-DD` as a JSON string, within the plausible history range.

    `days_ahead` is how far after today the date may be (see history.validation)."""

    default_error_messages = {
        "invalid": _("Use a date in the format YYYY-MM-DD."),
        "out_of_range": _("The date must be between {min_date} and {max_date}."),
    }

    def __init__(self, *, days_ahead: int = MAX_FUTURE_DAYS, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.days_ahead = days_ahead

    def to_internal_value(self, data: Any) -> date:
        if not isinstance(data, str):
            self.fail("invalid")
        try:
            value = parse_iso_date(data)
        except ValueError:
            self.fail("invalid")
        if not in_history_range(value, self.days_ahead):
            self.fail(
                "out_of_range",
                min_date=MIN_HISTORY_DATE.isoformat(),
                max_date=max_history_date(self.days_ahead).isoformat(),
            )
        return value

    def to_representation(self, value: date) -> str:
        return value.isoformat()


class StrictChoiceField(serializers.ChoiceField):
    """One of the listed choices, sent as a JSON string exactly."""

    default_error_messages = {"invalid_choice": _("Choose one of the allowed values.")}

    def to_internal_value(self, data: Any) -> Any:
        if not isinstance(data, str) or data not in self.choice_strings_to_values:
            self.fail("invalid_choice")
        return self.choice_strings_to_values[data]


class ExactDecimalField(StrictDecimalField):
    """DRF reads "" and "  " as null for a decimal that allows null. Here they are refused."""

    def validate_empty_values(self, data: Any) -> tuple[bool, Any]:
        if isinstance(data, str):
            return (False, data)
        return serializers.Field.validate_empty_values(self, data)


class ExactRelatedField(TenantRelatedField):
    """DRF turns "" into null for a related field. Here "" is refused like any non-integer."""

    def run_validation(self, data: Any = serializers.empty) -> Any:
        return serializers.Field.run_validation(self, data)


# ---- base ------------------------------------------------------------------------------------

LOCATION_MESSAGES = {
    "location_required": _(
        "A location is required: send a location id, or set use_default_location to true."
    ),
    "location_conflict": _("Send either a location or use_default_location, not both."),
}


class HistorySerializer(StrictFieldsSerializer):
    """Shared behaviour: item, location, the location rule, uniqueness, the service calls."""

    item = ExactRelatedField(model=Item)
    location = ExactRelatedField(model=Location, required=False)
    use_default_location = StrictBooleanField(write_only=True, required=False)
    item_sku = serializers.CharField(source="item.sku", read_only=True)
    item_name = serializers.CharField(source="item.name", read_only=True)
    item_stock_unit = serializers.CharField(source="item.stock_unit", read_only=True)
    location_code = serializers.CharField(source="location.code", read_only=True)

    record_model: ClassVar[type[Any]]
    # Model fields (besides the tenant) that must be unique together, and the message.
    unique_fields: ClassVar[tuple[str, ...]] = ()
    unique_message: ClassVar[Any] = ""

    # ---- validation ----
    def merged(self, attrs: dict[str, Any], name: str) -> Any:
        """The value a field will have after this request: sent, else the current one."""
        if name in attrs:
            return attrs[name]
        if self.instance is None:
            return None
        return self.fields[name].get_attribute(self.instance)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        self._resolve_location(attrs)
        self.check_rules(attrs)
        self._check_unique(attrs)
        return attrs

    def _resolve_location(self, attrs: dict[str, Any]) -> None:
        use_default = attrs.pop("use_default_location", None)
        if self.instance is not None and use_default is not None:
            raise _fail(
                "use_default_location",
                _("This field can only be used when creating a record."),
                "create_only",
            )
        if self.instance is not None and self.partial:
            return  # a PATCH that omits the location keeps the current one
        try:
            attrs["location"] = resolve_location(attrs.get("location"), bool(use_default))
        except LocationRuleError as exc:
            raise _fail("location", LOCATION_MESSAGES[exc.code], exc.code) from None
        except DefaultLocationMissing:
            raise _fail(
                "use_default_location",
                _("The organisation has no default location."),
                "no_default_location",
            ) from None

    def check_rules(self, attrs: dict[str, Any]) -> None:
        """Cross-field rules of the record type (uses `merged`). Override."""

    def _check_unique(self, attrs: dict[str, Any]) -> None:
        if not self.unique_fields:
            return
        taken = self.record_model.objects.filter(
            **{name: self.merged(attrs, name) for name in self.unique_fields}
        )
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(str(self.unique_message), code="unique")

    # ---- writes: always through history.services ----
    def create(self, validated_data: dict[str, Any]) -> Any:
        try:
            return create_record(self.record_model, **validated_data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(serializers.as_serializer_error(exc)) from None

    def update(self, instance: Any, validated_data: dict[str, Any]) -> Any:
        try:
            with transaction.atomic():
                saved = super().update(instance, validated_data)
                validate_record(saved)  # the model rules again; a failure rolls the save back
        except DjangoValidationError as exc:
            raise serializers.ValidationError(serializers.as_serializer_error(exc)) from None
        return saved


def _quantity(**kwargs: Any) -> StrictQuantityField:
    return StrictQuantityField(help_text="Above zero, in stock units.", **kwargs)


def _money(**kwargs: Any) -> ExactDecimalField:
    return ExactDecimalField(
        max_digits=UNIT_MAX_DIGITS,
        decimal_places=UNIT_DECIMAL_PLACES,
        min_value=Decimal("0"),
        **kwargs,
    )


# ---- sale ------------------------------------------------------------------------------------


class SaleSerializer(HistorySerializer):
    date = StrictDateField(days_ahead=PAST_EVENT_FUTURE_DAYS)
    quantity = _quantity()
    unit_price = _money(allow_null=True, required=False)

    record_model = Sale

    class Meta:
        model = Sale
        fields = [
            "id",
            "date",
            "item",
            "item_sku",
            "item_name",
            "item_stock_unit",
            "location",
            "location_code",
            "use_default_location",
            "quantity",
            "unit_price",
        ]
        read_only_fields = ["id"]
        validators: ClassVar[list[Any]] = []


# ---- purchase --------------------------------------------------------------------------------


class PurchaseSerializer(HistorySerializer):
    supplier = ExactRelatedField(model=Supplier)
    supplier_part = ExactRelatedField(model=SupplierPart, allow_null=True, required=False)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    ordered_date = StrictDateField()
    received_date = StrictDateField(
        days_ahead=PAST_EVENT_FUTURE_DAYS, allow_null=True, required=False
    )
    quantity = _quantity()
    unit_cost = _money()
    proposal = ExactRelatedField(
        model=Proposal,
        required=False,
        allow_null=True,
        help_text="The purchase order made here that this purchase records. Its quantity then "
        "counts as recorded, and the rest of the order stays on order. Null: not named.",
    )

    record_model = Purchase

    class Meta:
        model = Purchase
        fields = [
            "id",
            "supplier",
            "supplier_name",
            "item",
            "item_sku",
            "item_name",
            "item_stock_unit",
            "supplier_part",
            "proposal",
            "location",
            "location_code",
            "use_default_location",
            "ordered_date",
            "received_date",
            "quantity",
            "unit_cost",
        ]
        read_only_fields = ["id"]
        validators: ClassVar[list[Any]] = []

    def update(self, instance: Any, validated_data: dict[str, Any]) -> Any:
        previous = (instance.item_id, instance.supplier_part_id, instance.supplier_id)
        try:
            with transaction.atomic():
                saved = super(HistorySerializer, self).update(instance, validated_data)
                # Only a CHANGED item or supplier part is checked (it may be inactive by now).
                check_purchase_references(
                    saved,
                    previous_item_id=previous[0],
                    previous_part_id=previous[1],
                    previous_supplier_id=previous[2],
                )
                validate_record(saved)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(serializers.as_serializer_error(exc)) from None
        return saved

    def check_rules(self, attrs: dict[str, Any]) -> None:
        ordered = self.merged(attrs, "ordered_date")
        received = self.merged(attrs, "received_date")
        if received is not None and ordered is not None and received < ordered:
            raise _fail(
                "received_date",
                _("The received date cannot be before the ordered date."),
                "received_before_ordered",
            )
        part = self.merged(attrs, "supplier_part")
        if part is not None:
            supplier, item = self.merged(attrs, "supplier"), self.merged(attrs, "item")
            if part.supplier_id != supplier.pk or part.item_id != item.pk:
                raise _fail(
                    "supplier_part",
                    _("The supplier part must belong to the selected supplier and item."),
                    "supplier_part_mismatch",
                )
        self._check_proposal(attrs)

    def _check_proposal(self, attrs: dict[str, Any]) -> None:
        """Only what changed is checked again: an old link never stops the change of a received
        date."""
        proposal, supplier, item, ordered = (
            self.merged(attrs, name) for name in ("proposal", "supplier", "item", "ordered_date")
        )
        if proposal is None:
            return
        old = self.instance
        named = old is not None and proposal == old.proposal  # it names this order already
        same_day = old is not None and ordered == old.ordered_date
        if not (named and same_day) and not can_be_recorded_on(proposal, ordered):
            raise _fail(
                "proposal",
                _(
                    "The ordered date must be from the approval of the purchase order on, and not "
                    "after its cancellation."
                ),
                "proposal_date_mismatch",
            )
        same_goods = old is not None and (supplier, item) == (old.supplier, old.item)
        if not (named and same_goods) and not can_be_recorded(proposal, supplier, item):
            raise _fail(
                "proposal",
                _(
                    "Choose a purchase order that was approved, of the selected supplier and with "
                    "the selected item."
                ),
                "proposal_mismatch",
            )


# ---- stock record (a count) ------------------------------------------------------------------


class StockRecordSerializer(HistorySerializer):
    as_of_date = StrictDateField(days_ahead=PAST_EVENT_FUTURE_DAYS)
    on_hand = StrictQuantityField(min_value=Decimal("0"), help_text="Zero or more, in stock units.")
    source = StrictChoiceField(choices=StockRecord.Source.choices, required=False)  # type: ignore[assignment]
    is_stockout = StrictBooleanField(required=False)

    unique_fields = ("item", "location", "as_of_date")
    unique_message = _("A stock count for this item, location and date already exists.")

    record_model = StockRecord

    class Meta:
        model = StockRecord
        fields = [
            "id",
            "as_of_date",
            "item",
            "item_sku",
            "item_name",
            "item_stock_unit",
            "location",
            "location_code",
            "use_default_location",
            "on_hand",
            "source",
            "is_stockout",
        ]
        read_only_fields = ["id"]
        validators: ClassVar[list[Any]] = []

    def check_rules(self, attrs: dict[str, Any]) -> None:
        if self.merged(attrs, "is_stockout") and self.merged(attrs, "on_hand") > 0:
            raise _fail("is_stockout", STOCKOUT_WITH_STOCK, "stockout_with_stock")


# ---- stock adjustment ------------------------------------------------------------------------


class StockAdjustmentSerializer(HistorySerializer):
    date = StrictDateField(days_ahead=PAST_EVENT_FUTURE_DAYS)
    delta = StrictQuantityField(min_value=None, help_text="Signed and never zero, in stock units.")
    reason = StrictChoiceField(choices=StockAdjustment.Reason.choices)
    note = StrictCharField(max_length=NOTE_MAX_LENGTH, allow_blank=True, required=False)

    record_model = StockAdjustment

    class Meta:
        model = StockAdjustment
        fields = [
            "id",
            "date",
            "item",
            "item_sku",
            "item_name",
            "item_stock_unit",
            "location",
            "location_code",
            "use_default_location",
            "delta",
            "reason",
            "note",
        ]
        read_only_fields = ["id"]
        validators: ClassVar[list[Any]] = []

    def validate_delta(self, value: Decimal) -> Decimal:
        if value == 0:
            raise serializers.ValidationError(_("The change must not be zero."), code="zero_delta")
        return value


# ---- stockout period -------------------------------------------------------------------------


class StockoutPeriodSerializer(HistorySerializer):
    start_date = StrictDateField(days_ahead=PAST_EVENT_FUTURE_DAYS)
    end_date = StrictDateField(allow_null=True, required=False)

    unique_fields = ("item", "location", "start_date")
    unique_message = _("A stockout period for this item, location and start date already exists.")

    record_model = StockoutPeriod

    class Meta:
        model = StockoutPeriod
        fields = [
            "id",
            "item",
            "item_sku",
            "item_name",
            "item_stock_unit",
            "location",
            "location_code",
            "use_default_location",
            "start_date",
            "end_date",
        ]
        read_only_fields = ["id"]
        validators: ClassVar[list[Any]] = []

    def check_rules(self, attrs: dict[str, Any]) -> None:
        start, end = self.merged(attrs, "start_date"), self.merged(attrs, "end_date")
        if end is not None and start is not None and end < start:
            raise _fail(
                "end_date",
                _("The end date cannot be before the start date."),
                "end_before_start",
            )


# ---- stock overview (read only) --------------------------------------------------------------


class StockOverviewSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    """An active item with its latest count. Both count fields are null when it was never counted:
    a missing count is said, never shown as zero."""

    latest_on_hand = serializers.DecimalField(
        max_digits=QUANTITY_MAX_DIGITS,
        decimal_places=QUANTITY_DECIMAL_PLACES,
        allow_null=True,
        read_only=True,
    )
    latest_count_date = serializers.DateField(allow_null=True, read_only=True)
    forecast = ItemForecastSerializer(
        source="run_forecast",
        allow_null=True,
        read_only=True,
        help_text="From the last completed run; null when that run did not cover the item.",
    )

    class Meta:
        model = Item
        fields = [
            "id",
            "sku",
            "name",
            "stock_unit",
            "latest_on_hand",
            "latest_count_date",
            "forecast",
        ]
        read_only_fields = fields
