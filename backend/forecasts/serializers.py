"""Response bodies of the forecast API. Messages are in the caller's language."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from engine.forecasting import ForecastStatus
from engine.selection import ChoiceReason
from engine.tiers import NeedCode, Tier, TierReason, TierStatus
from engine.weekly import WeekState, first_open_week

from .messages import ITEM_MESSAGES, RUN_MESSAGES, missing_sales_message, need_message
from .models import Forecast, ForecastRun, RateStatus, RunError, RunStatus
from .services import stored_weeks


class ForecastRunErrorSerializer(serializers.Serializer[Any]):
    code = serializers.ChoiceField(choices=RunError.values)
    message = serializers.CharField()


class MissingSalesSerializer(serializers.Serializer[Any]):
    first_day = serializers.DateField(help_text="A Monday: also where the forecasts start.")
    last_day = serializers.DateField(help_text="A Sunday.")
    weeks = serializers.IntegerField()
    message = serializers.CharField()


class ForecastRunSerializer(serializers.ModelSerializer[ForecastRun]):
    status = serializers.ChoiceField(choices=RunStatus.values)
    error = serializers.SerializerMethodField(help_text="Why the run failed; null if it did not.")
    missing_sales = serializers.SerializerMethodField(
        help_text="The latest complete weeks without a sale of any item, taken as not imported. "
        "The forecasts cover them first. Null when there are none, and until a worker starts."
    )
    total_items = serializers.IntegerField(
        allow_null=True, help_text="The active items; null until a worker starts the run."
    )
    forecast_items = serializers.IntegerField(help_text="Items that got a forecast so far.")
    insufficient_items = serializers.IntegerField(help_text="Items without enough data so far.")
    failed_items = serializers.IntegerField(help_text="Items that failed so far.")
    first_week = serializers.SerializerMethodField(
        help_text="The Monday of the first week that this run forecasts."
    )
    holiday_country = serializers.CharField(
        help_text="The country whose public holidays the models could use. Empty when the "
        "organisation had none: then no forecast uses holidays."
    )
    exchange_rate_currency = serializers.CharField(
        help_text="The currency whose rate against the euro the models could use. Empty when the "
        "organisation chose none."
    )
    exchange_rate_status = serializers.ChoiceField(
        choices=RateStatus.values,
        allow_blank=True,
        help_text="`unavailable`: recent rates were missing, so no forecast of the run uses the "
        "exchange rate. Empty without a currency, or until the run starts.",
    )

    class Meta:
        model = ForecastRun
        fields = [
            "id",
            "status",
            "error",
            "data_cutoff",
            "first_week",
            "missing_sales",
            "review_period_days",
            "holiday_country",
            "exchange_rate_currency",
            "exchange_rate_status",
            "total_items",
            "forecast_items",
            "insufficient_items",
            "failed_items",
            "created_at",
            "started_at",
            "finished_at",
        ]
        read_only_fields = fields

    def get_first_week(self, run: ForecastRun) -> date:
        return first_open_week(run.data_cutoff)

    @extend_schema_field(ForecastRunErrorSerializer(allow_null=True))
    def get_error(self, run: ForecastRun) -> dict[str, str] | None:
        if not run.error_code:
            return None
        return {"code": run.error_code, "message": str(RUN_MESSAGES[run.error_code])}

    @extend_schema_field(MissingSalesSerializer(allow_null=True))
    def get_missing_sales(self, run: ForecastRun) -> dict[str, Any] | None:
        weeks = run.missing_sales_weeks
        if not weeks:
            return None
        return {
            "first_day": weeks[0].isoformat(),
            "last_day": (weeks[-1] + timedelta(days=6)).isoformat(),
            "weeks": len(weeks),
            "message": missing_sales_message(weeks),
        }


class TierNeedSerializer(serializers.Serializer[Any]):
    code = serializers.ChoiceField(choices=[code.value for code in NeedCode])
    have = serializers.IntegerField(allow_null=True)
    required = serializers.IntegerField(allow_null=True)  # type: ignore[assignment]
    message = serializers.SerializerMethodField(help_text="What to add or correct.")

    def get_message(self, need: dict[str, Any]) -> str:
        return need_message(need)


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
    covariates = serializers.ListField(
        child=serializers.CharField(),
        help_text="The outside signals that the model used, such as `holidays` or "
        "`exchange_rate_usd`: only those that made it better in the backtest.",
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
            "covariates",
            "horizon_weeks",
            "low_level",
            "high_level",
            "periods",
        ]
        read_only_fields = fields

    def get_message(self, forecast: Forecast) -> str:
        return str(ITEM_MESSAGES.get(forecast.status, ""))


class ForecastHistoryWeekSerializer(serializers.Serializer[Any]):
    week_start = serializers.DateField(help_text="A Monday.")
    sold = serializers.CharField()
    state = serializers.ChoiceField(
        choices=[state.value for state in WeekState],
        help_text="The sales of a STOCKOUT week are not used: demand may have been higher.",
    )


class ForecastDetailSerializer(ForecastSerializer):
    """One forecast with the weekly sales it was made from, for the chart."""

    item_stock_unit = serializers.CharField(source="item.stock_unit")
    history = serializers.SerializerMethodField(
        help_text="As the model saw it, oldest first. Empty when no model ran."
    )

    class Meta(ForecastSerializer.Meta):
        fields = [*ForecastSerializer.Meta.fields, "item_stock_unit", "history"]
        read_only_fields = fields

    @extend_schema_field(ForecastHistoryWeekSerializer(many=True))
    def get_history(self, forecast: Forecast) -> list[dict[str, str]]:
        return [
            {
                "week_start": week.week_start.isoformat(),
                "sold": str(week.sold),
                "state": week.state.value,
            }
            for week in stored_weeks(forecast)
        ]


class ItemForecastSerializer(serializers.ModelSerializer[Forecast]):
    """The forecast of an item in the last completed run, short enough for a list."""

    status = serializers.ChoiceField(choices=[status.value for status in ForecastStatus])
    tier = serializers.IntegerField(
        allow_null=True, help_text="0 to 3; null when the item failed before it had a tier."
    )
    tier_reasons = serializers.ListField(
        child=serializers.ChoiceField(choices=[reason.value for reason in TierReason])
    )
    first_period = serializers.SerializerMethodField(
        help_text="The week of the run's `first_week`; null without a forecast."
    )

    class Meta:
        model = Forecast
        fields = [
            "id",
            "status",
            "tier",
            "tier_reasons",
            "low_confidence",
            "demoted_from",
            "last_data_date",
            "first_period",
        ]
        read_only_fields = fields

    @extend_schema_field(ForecastPeriodSerializer(allow_null=True))
    def get_first_period(self, forecast: Forecast) -> dict[str, str] | None:
        # The forecast covers the weeks without imported sales first, and those are past.
        first = first_open_week(forecast.data_cutoff).isoformat()
        return next((week for week in forecast.periods if week["week_start"] >= first), None)


class TierCountSerializer(serializers.Serializer[Any]):
    tier = serializers.ChoiceField(choices=[tier.value for tier in Tier])
    name = serializers.CharField()
    items = serializers.IntegerField()


class NeedCountSerializer(serializers.Serializer[Any]):
    code = serializers.ChoiceField(choices=[code.value for code in NeedCode])
    label = serializers.CharField()  # type: ignore[assignment]
    items = serializers.IntegerField()


class TierReportSerializer(serializers.Serializer[Any]):
    """The items that are active now, by the tier that the run gave them."""

    run = serializers.IntegerField()
    data_cutoff = serializers.DateField()
    total_items = serializers.IntegerField(
        help_text="The active items: the sum of the tiers, failed_items and not_covered_items."
    )
    tiers = TierCountSerializer(many=True, help_text="Every tier, also those without items.")
    failed_items = serializers.IntegerField(help_text="Items that failed before they had a tier.")
    not_covered_items = serializers.IntegerField(
        help_text="Items that are not in the run: added or activated after it started."
    )
    needs = NeedCountSerializer(
        many=True,
        help_text="How many items need each kind of data to rise one tier, the most common first. "
        "An item can need several.",
    )
