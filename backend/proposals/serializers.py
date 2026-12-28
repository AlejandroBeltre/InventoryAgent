"""Response bodies of the proposal API. Messages are in the caller's language."""

from __future__ import annotations

from typing import Any

from django.utils.translation import get_language
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from tenants.models import Currency

from .messages import reason_message
from .models import STATUSES, ItemPlan, Proposal, ProposalLine, ProposalRun, Reason, Source, State


class ProposalRunSerializer(serializers.ModelSerializer[ProposalRun]):
    forecast_run = serializers.IntegerField(source="forecast_run_id")
    as_of = serializers.DateField(help_text="The last day whose stock and orders were read.")
    total_items = serializers.IntegerField(help_text="The active items: the sum of the others.")
    order_items = serializers.IntegerField(help_text="Items that are in a proposal.")
    no_order_items = serializers.IntegerField(help_text="Items that need no order now.")
    insufficient_items = serializers.IntegerField(help_text="Items without the data for a plan.")
    failed_items = serializers.IntegerField(help_text="Items that failed with an error.")

    class Meta:
        model = ProposalRun
        fields = [
            "id",
            "forecast_run",
            "as_of",
            "total_items",
            "order_items",
            "no_order_items",
            "insufficient_items",
            "failed_items",
            "created_at",
        ]
        read_only_fields = fields


class ProposalSerializer(serializers.ModelSerializer[Proposal]):
    run = serializers.IntegerField(source="run_id")
    supplier = serializers.IntegerField(source="supplier_id")
    supplier_name = serializers.CharField(source="supplier.name")
    state = serializers.ChoiceField(choices=State.values)
    currency_code = serializers.ChoiceField(
        choices=Currency.values,
        allow_null=True,
        help_text="Null when the organisation had not chosen its currency.",
    )
    line_count = serializers.IntegerField()
    total = serializers.DecimalField(
        max_digits=30, decimal_places=2, help_text="The sum of the amounts of the lines."
    )

    class Meta:
        model = Proposal
        fields = [
            "id",
            "run",
            "supplier",
            "supplier_name",
            "state",
            "currency_code",
            "line_count",
            "total",
            "created_at",
        ]
        read_only_fields = fields


class PlanInputsSerializer(serializers.Serializer[Any]):
    """What the plan was computed from. Quantities are in stock units."""

    stock_unit = serializers.CharField()
    service_level = serializers.CharField()
    review_period_days = serializers.IntegerField()
    on_hand = serializers.CharField(
        allow_null=True, help_text="The last count plus the movements recorded after it."
    )
    count_date = serializers.DateField(allow_null=True)
    stock_date = serializers.DateField(
        allow_null=True, help_text="The last day whose sales are in on_hand."
    )
    on_order = serializers.CharField(
        help_text="Ordered and not received yet, or approved and not recorded as a purchase yet."
    )
    oldest_open_order = serializers.DateField(allow_null=True)
    tier = serializers.IntegerField(allow_null=True)
    tier_status = serializers.CharField(allow_null=True)
    model = serializers.CharField(allow_null=True)
    low_confidence = serializers.BooleanField(allow_null=True)
    supplier = serializers.IntegerField(allow_null=True)
    lead_time_days = serializers.IntegerField(allow_null=True)
    moq = serializers.CharField(allow_null=True)
    pack_size = serializers.CharField(allow_null=True)
    pack_unit = serializers.CharField(allow_null=True)
    unit_cost = serializers.CharField(allow_null=True)
    horizon_weeks = serializers.IntegerField(allow_null=True)
    min_stock = serializers.CharField(allow_null=True, help_text="Null without a manual rule.")
    max_stock = serializers.CharField(allow_null=True, help_text="Null without a manual rule.")
    last_data_date = serializers.DateField(
        allow_null=True,
        help_text="The last sale or stock record. Null without a manual rule, or without any.",
    )
    inconsistent_stock = serializers.BooleanField(
        allow_null=True,
        help_text="The stock records contradict each other. Null without a manual rule.",
    )


class PlanNumbersSerializer(serializers.Serializer[Any]):
    """What the rule computed. Quantities are in stock units. The demand and the reorder point are
    null under a manual rule, which has no forecast."""

    demand_from = serializers.DateField(allow_null=True)
    demand_to = serializers.DateField(allow_null=True)
    missing_sales_weeks = serializers.IntegerField(
        allow_null=True, help_text="Past weeks in the demand, because their sales are not imported."
    )
    expected_demand = serializers.CharField(allow_null=True)
    reorder_point = serializers.CharField(
        allow_null=True, help_text="The demand at the service level."
    )
    position = serializers.CharField(help_text="In stock plus on order.")
    shortage = serializers.CharField()
    packs = serializers.IntegerField()
    quantity = serializers.CharField()
    above_maximum = serializers.CharField(
        allow_null=True,
        help_text="What rounding up brings over max_stock. Null without a manual rule.",
    )


class ItemPlanSerializer(serializers.ModelSerializer[ItemPlan]):
    run = serializers.IntegerField(source="run_id")
    item = serializers.IntegerField(source="item_id")
    item_sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    source = serializers.ChoiceField(  # type: ignore[assignment]
        choices=Source.values, help_text="The rule that made the plan."
    )
    status = serializers.ChoiceField(choices=STATUSES)
    reason = serializers.ChoiceField(choices=Reason.values)
    message = serializers.SerializerMethodField(help_text="The reason in words.")
    forecast = serializers.IntegerField(source="forecast_id", allow_null=True)
    supplier_part = serializers.IntegerField(source="supplier_part_id", allow_null=True)
    inputs = PlanInputsSerializer()
    numbers = serializers.SerializerMethodField(
        help_text="Null unless the status is ORDER or NO_ORDER."
    )

    class Meta:
        model = ItemPlan
        fields = [
            "id",
            "run",
            "item",
            "item_sku",
            "item_name",
            "source",
            "status",
            "reason",
            "message",
            "formula_version",
            "forecast",
            "supplier_part",
            "inputs",
            "numbers",
        ]
        read_only_fields = fields

    def get_message(self, plan: ItemPlan) -> str:
        return reason_message(plan)

    @extend_schema_field(PlanNumbersSerializer(allow_null=True))
    def get_numbers(self, plan: ItemPlan) -> dict[str, Any] | None:
        return PlanNumbersSerializer(plan.numbers).data if plan.numbers else None


class ProposalLineSerializer(serializers.ModelSerializer[ProposalLine]):
    proposal = serializers.IntegerField(source="proposal_id")
    item = serializers.IntegerField(source="item_id")
    item_sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    supplier_part = serializers.IntegerField(source="supplier_part_id")
    amount = serializers.DecimalField(max_digits=30, decimal_places=2)
    explanation = serializers.SerializerMethodField(help_text="In the caller's language.")
    plan = ItemPlanSerializer(help_text="The numbers and versions behind the line.")

    class Meta:
        model = ProposalLine
        fields = [
            "id",
            "proposal",
            "item",
            "item_sku",
            "item_name",
            "supplier_part",
            "quantity",
            "unit_cost",
            "amount",
            "explanation",
            "plan",
        ]
        read_only_fields = fields

    def get_explanation(self, line: ProposalLine) -> str:
        return str(line.explanation[(get_language() or "en").split("-")[0]])
