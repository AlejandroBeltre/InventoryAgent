"""Response bodies of the forecast API. Messages are in the caller's language."""

from __future__ import annotations

from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from engine.forecasting import ForecastStatus
from engine.selection import ChoiceReason
from engine.tiers import NeedCode, TierReason, TierStatus

from .messages import ITEM_MESSAGES, RUN_MESSAGES
from .models import Forecast, ForecastRun, RunError, RunStatus


class ForecastRunErrorSerializer(serializers.Serializer[Any]):
    code = serializers.ChoiceField(choices=RunError.values)
    message = serializers.CharField()


class ForecastRunSerializer(serializers.ModelSerializer[ForecastRun]):
    status = serializers.ChoiceField(choices=RunStatus.values)
    error = serializers.SerializerMethodField(help_text="Why the run failed; null if it did not.")
    total_items = serializers.IntegerField(
        allow_null=True, help_text="The active items; null until a worker starts the run."
    )
    forecast_items = serializers.IntegerField(help_text="Items that got a forecast so far.")
    insufficient_items = serializers.IntegerField(help_text="Items without enough data so far.")
    failed_items = serializers.IntegerField(help_text="Items that failed so far.")

    class Meta:
        model = ForecastRun
        fields = [
            "id",
            "status",
            "error",
            "data_cutoff",
            "review_period_days",
            "total_items",
            "forecast_items",
            "insufficient_items",
            "failed_items",
            "created_at",
            "started_at",
            "finished_at",
        ]
        read_only_fields = fields

    @extend_schema_field(ForecastRunErrorSerializer(allow_null=True))
    def get_error(self, run: ForecastRun) -> dict[str, str] | None:
        if not run.error_code:
            return None
        return {"code": run.error_code, "message": str(RUN_MESSAGES[run.error_code])}


class TierNeedSerializer(serializers.Serializer[Any]):
    code = serializers.ChoiceField(choices=[code.value for code in NeedCode])
    have = serializers.IntegerField(allow_null=True)
    required = serializers.IntegerField(allow_null=True)  # type: ignore[assignment]


class ForecastPeriodSerializer(serializers.Serializer[Any]):
    week_start = serializers.DateField(help_text="A Monday.")
    low = serializers.CharField()
    median = serializers.CharField()
    high = serializers.CharField()


class ForecastSerializer(serializers.ModelSerializer[Forecast]):
    run = serializers.IntegerField(source="run_id", allow_null=True)
    item = serializers.IntegerField(source="item_id")
    item_sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    location = serializers.IntegerField(source="location_id")
    status = serializers.ChoiceField(choices=[status.value for status in ForecastStatus])
    message = serializers.SerializerMethodField(help_text="Why there is no forecast, or empty.")
    tier = serializers.IntegerField(
        allow_null=True, help_text="0 to 3; null when the item failed before it had a tier."
    )
    tier_status = serializers.ChoiceField(
        choices=[status.value for status in TierStatus],
        allow_blank=True,
        help_text="Warnings about the data, also when there is a forecast. Empty without a tier.",
    )
    tier_reasons = serializers.ListField(
        child=serializers.ChoiceField(choices=[reason.value for reason in TierReason])
    )
    tier_needs = TierNeedSerializer(many=True, help_text="What would raise the tier.")
    model_name = serializers.CharField(help_text="Empty when no model ran.")
    model_choice = serializers.ChoiceField(
        choices=[reason.value for reason in ChoiceReason],
        allow_blank=True,
        help_text="Why this model was used. Empty when no model was chosen.",
    )
    low_confidence = serializers.BooleanField(
        allow_null=True,
        help_text="True when no backtest supports the model, as always at tier 1. Null when no "
        "model was chosen.",
    )
    model_error = serializers.DecimalField(
        max_digits=24,
        decimal_places=6,
        allow_null=True,
        help_text="Mean pinball loss of the model in the backtest, in stock units; lower is "
        "better. Null without a backtest.",
    )
    baseline_error = serializers.DecimalField(
        max_digits=24,
        decimal_places=6,
        allow_null=True,
        help_text="The same for the naive baseline, on the same past weeks.",
    )
    periods = ForecastPeriodSerializer(many=True)

    class Meta:
        model = Forecast
        fields = [
            "id",
            "run",
            "item",
            "item_sku",
            "item_name",
            "location",
            "status",
            "message",
            "data_cutoff",
            "created_at",
            "tier",
            "tier_status",
            "tier_reasons",
            "tier_needs",
            "demoted_from",
            "last_data_date",
            "model_name",
            "model_choice",
            "low_confidence",
            "model_error",
            "baseline_error",
            "horizon_weeks",
            "low_level",
            "high_level",
            "periods",
        ]
        read_only_fields = fields

    def get_message(self, forecast: Forecast) -> str:
        return str(ITEM_MESSAGES.get(forecast.status, ""))
