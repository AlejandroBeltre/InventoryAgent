from __future__ import annotations

from dataclasses import asdict
from typing import Any

from catalog.models import Category
from catalog.serializers import (
    StrictDecimalField,
    StrictFieldsSerializer,
    StrictIntegerField,
    TenantRelatedField,
)
from django.db import models
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from tenants.context import get_current_tenant

from engine.risk import DEFAULT_THRESHOLDS

from .models import (
    BUDGET_DECIMAL_PLACES,
    BUDGET_MAX,
    BUDGET_MAX_DIGITS,
    BUDGET_MIN,
    REVIEW_PERIOD_MAX,
    REVIEW_PERIOD_MIN,
    RISK_LIMIT_PAIRS,
    RISK_LIMITS,
    SERVICE_LEVEL_DECIMAL_PLACES,
    SERVICE_LEVEL_MAX,
    SERVICE_LEVEL_MAX_DIGITS,
    SERVICE_LEVEL_MIN,
    PolicySettings,
    RiskSettings,
)
from .services import Source, risk_thresholds

SOURCES = [source.value for source in Source]


def _source() -> Any:
    return serializers.ChoiceField(choices=SOURCES)


class EffectiveServiceLevelSerializer(serializers.Serializer):  # type: ignore[type-arg]
    value = serializers.DecimalField(
        max_digits=SERVICE_LEVEL_MAX_DIGITS, decimal_places=SERVICE_LEVEL_DECIMAL_PLACES
    )
    source: Any = _source()


class EffectiveBudgetCapSerializer(serializers.Serializer):  # type: ignore[type-arg]
    value = serializers.DecimalField(
        max_digits=BUDGET_MAX_DIGITS,
        decimal_places=BUDGET_DECIMAL_PLACES,
        allow_null=True,
        help_text="Null: no cap.",
    )
    source: Any = _source()


class EffectiveReviewPeriodSerializer(serializers.Serializer):  # type: ignore[type-arg]
    value = serializers.IntegerField()
    source: Any = _source()


class EffectivePolicySerializer(serializers.Serializer):  # type: ignore[type-arg]
    """The values that apply, and where each one comes from."""

    service_level = EffectiveServiceLevelSerializer()
    monthly_budget_cap = EffectiveBudgetCapSerializer()
    review_period_days = EffectiveReviewPeriodSerializer()


class PolicySettingsSerializer(StrictFieldsSerializer):
    """Null: not set here, so inherited. `effective` has the values that apply."""

    category = TenantRelatedField(
        model=Category,
        allow_null=True,
        help_text="Null: the settings of the whole organisation, which always exist.",
    )
    category_name = serializers.CharField(source="category.name", read_only=True, allow_null=True)
    service_level = StrictDecimalField(
        max_digits=SERVICE_LEVEL_MAX_DIGITS,
        decimal_places=SERVICE_LEVEL_DECIMAL_PLACES,
        min_value=SERVICE_LEVEL_MIN,
        max_value=SERVICE_LEVEL_MAX,
        required=False,
        allow_null=True,
        help_text='A fraction: "0.950" is 95%.',
    )
    monthly_budget_cap = StrictDecimalField(
        max_digits=BUDGET_MAX_DIGITS,
        decimal_places=BUDGET_DECIMAL_PLACES,
        min_value=BUDGET_MIN,
        max_value=BUDGET_MAX,
        required=False,
        allow_null=True,
        help_text="For one calendar month, in the currency of the organisation.",
    )
    review_period_days = StrictIntegerField(
        min_value=REVIEW_PERIOD_MIN, max_value=REVIEW_PERIOD_MAX, required=False, allow_null=True
    )
    effective = serializers.SerializerMethodField()

    class Meta:
        model = PolicySettings
        fields = [
            "id",
            "category",
            "category_name",
            "service_level",
            "monthly_budget_cap",
            "review_period_days",
            "effective",
        ]
        read_only_fields = ["id"]
        validators: list[Any] = []  # uniqueness is checked below, with the project's error code

    @extend_schema_field(EffectivePolicySerializer)
    def get_effective(self, obj: PolicySettings) -> Any:
        policy = self.context["policies"].for_category(obj.category_id)
        return EffectivePolicySerializer(asdict(policy)).data

    def validate_category(self, value: Category | None) -> Category | None:
        if self.instance is not None:
            if value != self.instance.category:
                raise serializers.ValidationError(
                    _("This field cannot be changed after creation."), "immutable"
                )
        elif PolicySettings.objects.filter(category=value).exists():
            message = (
                _("The organisation already has settings.")
                if value is None
                else _("This category already has settings.")
            )
            raise serializers.ValidationError(message, "unique")
        return value


_RISK_HELP = {
    "price_history_days": "Purchases of an item in so many days are its price history.",
    "price_min_purchases": "With fewer purchases a price counts as not checked.",
    "price_above_medium": "Percent above the typical price for a medium flag.",
    "price_above_high": "Percent above the typical price for a high flag.",
    "price_below_medium": "Percent below the typical price for a medium flag.",
    "quantity_medium": "The stock after the order, as a multiple of the need, for a medium flag.",
    "quantity_high": "The same for a high flag.",
    "duplicate_days": "Orders of an item in fewer days than this are compared.",
    "duplicate_tolerance": "Percent between two quantities that count as the same order.",
    "split_days": "Orders to a supplier in fewer days than this are added up.",
    "split_amount": "What they may reach together, in the currency of the organisation.",
}


class EffectiveRiskLimitsSerializer(serializers.ModelSerializer[Any]):
    """The limits that apply. `split_amount` is null while the organisation has no currency."""

    class Meta:
        model = RiskSettings
        fields = list(RISK_LIMITS)
        read_only_fields = fields
        extra_kwargs = {name: {"allow_null": name == "split_amount"} for name in RISK_LIMITS}


class RiskSettingsSerializer(StrictFieldsSerializer):
    """Null: the default. `effective` has the limits that apply."""

    # The bounds come from the validators of the columns.
    serializer_field_mapping = {
        models.PositiveSmallIntegerField: StrictIntegerField,
        models.DecimalField: StrictDecimalField,
        models.BigAutoField: serializers.IntegerField,
    }
    effective = serializers.SerializerMethodField()

    class Meta:
        model = RiskSettings
        fields = ["id", *RISK_LIMITS, "effective"]
        read_only_fields = ["id"]
        extra_kwargs = {name: {"help_text": text} for name, text in _RISK_HELP.items()}

    @extend_schema_field(EffectiveRiskLimitsSerializer)
    def get_effective(self, row: RiskSettings) -> Any:
        limits = risk_thresholds(row, get_current_tenant().currency_code)
        return EffectiveRiskLimitsSerializer(limits).data

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """A medium limit above the high one is refused, also when one of them is a default."""
        for medium, high in RISK_LIMIT_PAIRS:
            values = {
                name: attrs.get(name, getattr(self.instance, name)) for name in (medium, high)
            }
            applied = {
                name: getattr(DEFAULT_THRESHOLDS, name) if value is None else value
                for name, value in values.items()
            }
            if applied[medium] > applied[high]:
                message = _("The medium limit cannot be above the high limit.")
                raise serializers.ValidationError(
                    {name: message for name in (medium, high) if name in attrs}, "limits_order"
                )
        return attrs
