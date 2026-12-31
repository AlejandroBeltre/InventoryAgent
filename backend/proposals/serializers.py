"""Response bodies of the proposal API. Messages are in the caller's language."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from accounts.permissions import allowed_actions
from catalog.serializers import StrictCharField, StrictIntegerField, StrictQuantityField
from django.db.models import F
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from tenants.models import Currency

from .decisions import (
    CANCEL_REFUSALS,
    EDIT_REFUSALS,
    ORDER_REFUSALS,
    PDF_REFUSALS,
    REFUSALS,
    Refusal,
    approval_refusal,
    cancel_refusal,
    edit_refusal,
    mark_ordered_refusal,
    pdf_refusal,
    refusal,
)
from .messages import reason_message, risk_message
from .models import (
    REASON_LENGTH,
    REFERENCE_LENGTH,
    RISK_KINDS,
    RISK_REASONS,
    RISK_SEVERITIES,
    RISK_STATUSES,
    STATUSES,
    WITH_APPROVAL,
    Approval,
    Cancellation,
    ItemPlan,
    Placement,
    Proposal,
    ProposalEdit,
    ProposalLine,
    ProposalRun,
    Reason,
    Rejection,
    RiskCheck,
    Source,
    State,
)
from .risk import EarlierHighRisk, earlier_high_risks, risk_severity

# An approver sees that an item was in an order cancelled this recently. A default that the owner
# has not confirmed: longer than a week, because proposals are often made once a week.
RECENT_CANCELLATION_DAYS = 30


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
    supplier_name = serializers.CharField(help_text="As it was when the order was made.")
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
    risk_severity = serializers.SerializerMethodField(
        help_text="The highest severity of its risk checks, and HIGH when one is missing. Null "
        "only when all of them passed."
    )
    risk_checked = serializers.BooleanField(help_text="Whether it has every risk check.")
    high_risk_checks = serializers.IntegerField(help_text="Risk checks with the severity HIGH.")
    medium_risk_checks = serializers.IntegerField(help_text="With the severity MEDIUM.")
    unchecked_risk_checks = serializers.IntegerField(
        help_text="Those that could not be done because data is missing. They are MEDIUM, so "
        "medium_risk_checks counts them too."
    )

    expires_at = serializers.DateTimeField(
        help_text="From this moment nobody can approve it, also while its state is still proposed."
    )
    state_changed_at = serializers.DateTimeField(
        allow_null=True, help_text="Null while its state never changed."
    )
    revision = serializers.IntegerField(
        help_text="1, and one more with every edit, and with every approval that was refused "
        "because the risk checks had another outcome by then."
    )
    created_by_me = serializers.SerializerMethodField()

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
            "risk_severity",
            "risk_checked",
            "high_risk_checks",
            "medium_risk_checks",
            "unchecked_risk_checks",
            "expires_at",
            "created_at",
            "state_changed_at",
            "revision",
            "created_by_me",
        ]
        read_only_fields = fields

    def get_created_by_me(self, proposal: Any) -> bool:
        return bool(proposal.created_by_id == self.context["request"].user.pk)

    @extend_schema_field(serializers.ChoiceField(choices=RISK_SEVERITIES, allow_null=True))
    def get_risk_severity(self, proposal: Any) -> str | None:
        severity = risk_severity(proposal)
        return severity.value if severity else None


# Every member of the tenant sees who made, edited and decided its proposals, view-only members
# included (owner decision, 2026-12-28).
class PersonSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    email = serializers.EmailField()


class ApprovalSerializer(serializers.ModelSerializer[Approval]):
    approved_by = PersonSerializer()
    voided_by = PersonSerializer(allow_null=True)
    voided_at = serializers.DateTimeField(
        allow_null=True, help_text="When it stopped to count. Null while it is valid."
    )
    reason = serializers.CharField(help_text="Empty when there is a justification.")
    justification = serializers.CharField(
        help_text="Of the approval of a high-risk order. Empty for any other."
    )
    revision = serializers.IntegerField(
        allow_null=True, help_text="The revision of the risk checks that were approved."
    )
    risk_severity = serializers.ChoiceField(
        choices=RISK_SEVERITIES,
        allow_null=True,
        help_text="The highest severity then. Null when every check passed. When the revision is "
        "null too, it was not recorded.",
    )

    class Meta:
        model = Approval
        fields = [
            "id",
            "approved_by",
            "approved_at",
            "reason",
            "justification",
            "revision",
            "risk_severity",
            "content_hash",
            "voided_at",
            "voided_by",
        ]
        read_only_fields = fields


class RejectionSerializer(serializers.ModelSerializer[Rejection]):
    rejected_by = PersonSerializer()

    class Meta:
        model = Rejection
        fields = ["rejected_by", "rejected_at", "reason", "content_hash"]
        read_only_fields = fields


class CancellationSerializer(serializers.ModelSerializer[Cancellation]):
    cancelled_by = PersonSerializer()
    cancelled_from = serializers.ChoiceField(
        choices=WITH_APPROVAL, help_text="Its state before: ordered when it had been placed."
    )

    class Meta:
        model = Cancellation
        fields = ["cancelled_by", "cancelled_at", "cancelled_from", "reason", "content_hash"]
        read_only_fields = fields


class PlacementSerializer(serializers.ModelSerializer[Placement]):
    placed_by = PersonSerializer()
    placed_at = serializers.DateTimeField(help_text="When it was marked as ordered.")

    class Meta:
        model = Placement
        fields = ["order_reference", "placed_by", "placed_at"]
        read_only_fields = fields


class RecentCancellationSerializer(serializers.Serializer[Any]):
    """An item of a proposal that was in an order somebody cancelled not long ago."""

    item = serializers.IntegerField(source="item_id", help_text="Id of the item, as on the line.")
    proposal = serializers.IntegerField(source="proposal_id", help_text="Id of the cancelled one.")
    quantity = serializers.DecimalField(
        max_digits=14, decimal_places=3, help_text="In the cancelled order."
    )
    stock_unit = serializers.CharField(help_text="The unit of that quantity.")
    cancelled_from = serializers.ChoiceField(
        choices=WITH_APPROVAL, help_text="ordered when the order had been placed."
    )
    cancelled_at = serializers.DateTimeField()
    reason = serializers.CharField()


class ReasonField(StrictCharField):
    """Text that a person wrote: trimmed, and it may have several lines."""

    def run_validation(self, data: Any = serializers.empty) -> Any:
        if not isinstance(data, str):
            return super().run_validation(data)
        text = data.strip()
        super().run_validation(text.replace("\n", " "))
        return text


class RejectSerializer(serializers.Serializer[Any]):
    reason = ReasonField(max_length=REASON_LENGTH)
    content_hash = StrictCharField(
        max_length=80, help_text="content_hash of the proposal that the person saw."
    )


class ApproveSerializer(RejectSerializer):
    """One text: `justification` when the `risk_severity` is HIGH, `reason` when it is not."""

    reason = ReasonField(
        max_length=REASON_LENGTH, required=False, help_text="Unless the order is high risk."
    )
    justification = ReasonField(
        max_length=REASON_LENGTH, required=False, help_text="Of a high-risk order."
    )
    revision = StrictIntegerField(
        min_value=1, help_text="revision of the risk checks that the person saw."
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # decisions.py knows which of the two the order takes.
        if "reason" not in attrs and "justification" not in attrs:
            message = _("Send a reason, or a justification when the order is high risk.")
            raise serializers.ValidationError({"reason": [message]})
        return attrs


class CancelSerializer(RejectSerializer):
    state = serializers.ChoiceField(
        choices=WITH_APPROVAL, help_text="state of the proposal that the person saw."
    )


class LineQuantitySerializer(serializers.Serializer[Any]):
    line = StrictIntegerField(min_value=1, help_text="Id of a line of the proposal.")
    quantity = StrictQuantityField(help_text="The new quantity, in stock units.")


# Far more than an order has, and few enough to check and answer at once.
MAX_EDITED_LINES = 5000


class ShortListField(serializers.ListField):
    """Refuses a list that is too long before it reads the entries."""

    def to_internal_value(self, data: Any) -> Any:
        if isinstance(data, list) and self.max_length is not None and len(data) > self.max_length:
            self.fail("max_length", max_length=self.max_length)
        return super().to_internal_value(data)


class EditSerializer(serializers.Serializer[Any]):
    """Name only what changes. A line is changed or removed, not both."""

    lines = LineQuantitySerializer(  # type: ignore[call-arg]  # max_length is for the list
        many=True, required=False, max_length=MAX_EDITED_LINES
    )
    remove = ShortListField(
        child=StrictIntegerField(min_value=1),
        required=False,
        max_length=MAX_EDITED_LINES,
        help_text="Ids of the lines to remove. At least one line has to stay.",
    )
    content_hash = StrictCharField(
        max_length=80, help_text="content_hash of the proposal that the person saw."
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        remove = attrs.get("remove", [])
        named = [change["line"] for change in attrs.get("lines", [])] + remove
        if not named:
            raise serializers.ValidationError(_("Change or remove at least one line."))
        if len(set(named)) != len(named):
            raise serializers.ValidationError(_("Name each line only once."))
        return {
            "content_hash": attrs["content_hash"],
            "quantities": {change["line"]: change["quantity"] for change in attrs.get("lines", [])},
            "remove": remove,
        }


class LastEditSerializer(serializers.ModelSerializer[ProposalEdit]):
    edited_by = PersonSerializer()

    class Meta:
        model = ProposalEdit
        fields = ["edited_by", "edited_at"]
        read_only_fields = fields


class EarlierHighRiskSerializer(serializers.Serializer[Any]):
    """A check that was high risk in an earlier revision."""

    id = serializers.IntegerField(source="check.pk", help_text="Of the risk check.")
    kind = serializers.ChoiceField(source="check.kind", choices=RISK_KINDS)
    item_name = serializers.SerializerMethodField(
        help_text="Null for a check of the whole order. The item can be one that was removed."
    )
    message = serializers.SerializerMethodField(
        help_text="The reason in words, with its numbers, the last time that it was high risk."
    )
    found_at = serializers.DateTimeField(help_text="When it became high risk.")
    cleared_at = serializers.DateTimeField(
        help_text="When the checks no longer called it high risk."
    )
    edited_by = PersonSerializer(
        allow_null=True,
        help_text="Who edited the order just before that. Null when the checks ran again on the "
        "same contents.",
    )

    def get_item_name(self, risk: EarlierHighRisk) -> str | None:
        return risk.check.line.item_name if risk.check.line else None

    def get_message(self, risk: EarlierHighRisk) -> str:
        return risk_message(risk.check.reason, risk.check.numbers)


class RemovedLineSerializer(serializers.ModelSerializer[ProposalLine]):
    """An item that a person took out of the order."""

    item = serializers.IntegerField(source="item_id")
    item_sku = serializers.CharField(help_text="As it was when the order was made.")
    item_name = serializers.CharField(help_text="As it was when the order was made.")
    stock_unit = serializers.CharField(help_text="The unit of the quantity.")
    proposed_quantity = serializers.CharField(
        source="plan.numbers.quantity", help_text="What the system had proposed."
    )

    class Meta:
        model = ProposalLine
        fields = [
            "id",
            "item",
            "item_sku",
            "item_name",
            "stock_unit",
            "proposed_quantity",
            "removed_at",
        ]
        read_only_fields = fields


class MarkOrderedSerializer(serializers.Serializer[Any]):
    order_reference = StrictCharField(
        max_length=REFERENCE_LENGTH, help_text="How the supplier or the buyer names the order."
    )
    content_hash = StrictCharField(
        max_length=80, help_text="content_hash of the proposal that the person saw."
    )


_REFUSAL = serializers.ChoiceField(choices=REFUSALS, allow_null=True)


class ProposalDetailSerializer(ProposalSerializer):
    created_by = PersonSerializer()
    editors = serializers.SerializerMethodField(
        help_text="Everyone who edited it. None of them may approve it."
    )
    replaced_by_run = serializers.IntegerField(
        source="replaced_by_id",
        allow_null=True,
        help_text="The proposal run that cancelled it. Null when none did.",
    )
    content_hash = serializers.CharField(
        help_text="Of the contents of the order. A decision must name the hash of what was shown: "
        "read the lines after it, or check that their proposal_revision is its revision."
    )
    approval = serializers.SerializerMethodField(
        help_text="The latest approval, void or not. Null when nobody approved it."
    )
    rejection = serializers.SerializerMethodField(help_text="Null unless somebody rejected it.")
    approve_refusal = serializers.SerializerMethodField(
        help_text="Why the caller cannot approve it. Null when they can, after a fresh MFA check. "
        "`high_risk` comes from the stored risk checks. They run again at an approval, so it can "
        "have another answer."
    )
    reject_refusal = serializers.SerializerMethodField(
        help_text="Why the caller cannot reject it. Null when they can, after a fresh MFA check."
    )
    cancellation = serializers.SerializerMethodField(
        help_text="Null unless somebody cancelled it after its approval. When a proposal run "
        "cancelled it, see replaced_by_run."
    )
    cancel_refusal = serializers.SerializerMethodField(
        help_text="Why the caller cannot cancel it. Null when they can, after a fresh MFA check."
    )
    placement = serializers.SerializerMethodField(
        help_text="Null unless somebody marked it as ordered. It stays after a cancellation."
    )
    mark_ordered_refusal = serializers.SerializerMethodField(
        help_text="Why the caller cannot mark it as ordered. Null when they can."
    )
    pdf_refusal = serializers.SerializerMethodField(
        help_text="Why it has no PDF now. Null when it can be downloaded."
    )

    edit_refusal = serializers.SerializerMethodField(
        help_text="Why the caller cannot edit it. Null when they can."
    )
    last_edit = serializers.SerializerMethodField(help_text="Null when nobody edited it.")
    removed_lines = serializers.SerializerMethodField(
        help_text="The items that people took out of it. The order does not include them."
    )
    recent_cancellations = serializers.SerializerMethodField(
        help_text="Its items that were in an order somebody cancelled after its approval, at most "
        f"{RECENT_CANCELLATION_DAYS} days before this proposal was made, or since. That order may "
        "still arrive. Newest first. Empty once the proposal does not wait for a decision."
    )
    earlier_high_risks = serializers.SerializerMethodField(
        help_text="Why it was high risk before: the checks that were in an earlier revision. Empty "
        "while risk_severity is HIGH. It does not change who may approve it, or how."
    )

    class Meta(ProposalSerializer.Meta):
        fields = [
            *ProposalSerializer.Meta.fields,
            "created_by",
            "editors",
            "replaced_by_run",
            "content_hash",
            "approval",
            "rejection",
            "approve_refusal",
            "reject_refusal",
            "cancellation",
            "cancel_refusal",
            "edit_refusal",
            "last_edit",
            "removed_lines",
            "placement",
            "mark_ordered_refusal",
            "pdf_refusal",
            "recent_cancellations",
            "earlier_high_risks",
        ]
        read_only_fields = fields

    @extend_schema_field(PersonSerializer(many=True))
    def get_editors(self, proposal: Proposal) -> Any:
        edits = proposal.edits.select_related("edited_by")
        people = {edit.edited_by_id: edit.edited_by for edit in edits}
        return PersonSerializer(list(people.values()), many=True, context=self.context).data

    @extend_schema_field(ApprovalSerializer(allow_null=True))
    def get_approval(self, proposal: Proposal) -> Any:
        latest = proposal.approvals.select_related("approved_by", "voided_by").last()
        return ApprovalSerializer(latest, context=self.context).data if latest else None

    @extend_schema_field(RejectionSerializer(allow_null=True))
    def get_rejection(self, proposal: Proposal) -> Any:
        rejection = proposal.rejections.select_related("rejected_by").first()
        return RejectionSerializer(rejection, context=self.context).data if rejection else None

    @extend_schema_field(_REFUSAL)
    def get_approve_refusal(self, proposal: Proposal) -> str | None:
        return self._refusal(proposal) or approval_refusal(
            proposal, risk_severity(proposal), allowed_actions(self.context["request"])
        )

    @extend_schema_field(_REFUSAL)
    def get_reject_refusal(self, proposal: Proposal) -> str | None:
        return self._refusal(proposal)

    @extend_schema_field(CancellationSerializer(allow_null=True))
    def get_cancellation(self, proposal: Proposal) -> Any:
        cancellation = proposal.cancellations.select_related("cancelled_by").first()
        if cancellation is None:
            return None
        return CancellationSerializer(cancellation, context=self.context).data

    @extend_schema_field(serializers.ChoiceField(choices=CANCEL_REFUSALS, allow_null=True))
    def get_cancel_refusal(self, proposal: Proposal) -> str | None:
        return cancel_refusal(proposal, allowed_actions(self.context["request"]))

    @extend_schema_field(serializers.ChoiceField(choices=EDIT_REFUSALS, allow_null=True))
    def get_edit_refusal(self, proposal: Proposal) -> str | None:
        return edit_refusal(proposal, allowed_actions(self.context["request"]))

    @extend_schema_field(LastEditSerializer(allow_null=True))
    def get_last_edit(self, proposal: Proposal) -> Any:
        edit = proposal.edits.select_related("edited_by").last()
        return LastEditSerializer(edit, context=self.context).data if edit else None

    @extend_schema_field(RemovedLineSerializer(many=True))
    def get_removed_lines(self, proposal: Proposal) -> Any:
        rows = proposal.lines.filter(removed_at__isnull=False).select_related("plan")
        return RemovedLineSerializer(rows.order_by("pk"), many=True).data

    @extend_schema_field(PlacementSerializer(allow_null=True))
    def get_placement(self, proposal: Proposal) -> Any:
        placement = proposal.placements.select_related("placed_by").first()
        return PlacementSerializer(placement, context=self.context).data if placement else None

    @extend_schema_field(serializers.ChoiceField(choices=ORDER_REFUSALS, allow_null=True))
    def get_mark_ordered_refusal(self, proposal: Proposal) -> str | None:
        return mark_ordered_refusal(proposal, allowed_actions(self.context["request"]))

    @extend_schema_field(serializers.ChoiceField(choices=PDF_REFUSALS, allow_null=True))
    def get_pdf_refusal(self, proposal: Proposal) -> str | None:
        return pdf_refusal(proposal)

    @extend_schema_field(RecentCancellationSerializer(many=True))
    def get_recent_cancellations(self, proposal: Proposal) -> Any:
        if proposal.state != State.PROPOSED:
            return []
        since = proposal.created_at - timedelta(days=RECENT_CANCELLATION_DAYS)
        rows = (
            ProposalLine.objects.filter(
                item_id__in=proposal.lines.filter(removed_at__isnull=True).values("item_id"),
                removed_at__isnull=True,
                proposal__cancellations__cancelled_at__gte=since,
            )
            .order_by("-proposal__cancellations__cancelled_at", "pk")
            .annotate(
                cancelled_from=F("proposal__cancellations__cancelled_from"),
                cancelled_at=F("proposal__cancellations__cancelled_at"),
                reason=F("proposal__cancellations__reason"),
            )
        )
        return RecentCancellationSerializer(rows, many=True).data

    @extend_schema_field(EarlierHighRiskSerializer(many=True))
    def get_earlier_high_risks(self, proposal: Proposal) -> Any:
        return EarlierHighRiskSerializer(earlier_high_risks(proposal), many=True).data

    def _refusal(self, proposal: Proposal) -> Refusal | None:
        request = self.context["request"]
        return refusal(proposal, request.user.pk, allowed_actions(request))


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
    on_order_approved = serializers.CharField(
        allow_null=True,
        help_text="The part of on_order that is approved here and that no purchase records yet. "
        "Null in older plans.",
    )
    open_proposals = serializers.ListField(
        child=serializers.IntegerField(),
        allow_null=True,
        help_text="The proposals of on_order_approved. Null in older plans.",
    )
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
        help_text="The last sale or stock record. Null without a forecast, or without any.",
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
    item_sku = serializers.CharField(help_text="As it was when the order was made.")
    item_name = serializers.CharField(help_text="As it was when the order was made.")
    stock_unit = serializers.CharField(help_text="The unit of the quantity.")
    pack_unit = serializers.CharField()
    proposal_revision = serializers.IntegerField(
        source="proposal.revision", help_text="The revision of the proposal that the line is from."
    )
    supplier_part = serializers.IntegerField(source="supplier_part_id")
    amount = serializers.DecimalField(max_digits=30, decimal_places=2)
    explanation = serializers.SerializerMethodField(help_text="In the caller's language.")
    plan = ItemPlanSerializer(help_text="The numbers and versions behind the line.")

    class Meta:
        model = ProposalLine
        fields = [
            "id",
            "proposal",
            "proposal_revision",
            "item",
            "item_sku",
            "item_name",
            "supplier_part",
            "quantity",
            "stock_unit",
            "pack_size",
            "pack_unit",
            "unit_cost",
            "amount",
            "explanation",
            "plan",
        ]
        read_only_fields = fields

    def get_explanation(self, line: ProposalLine) -> str:
        return str(line.explanation[(get_language() or "en").split("-")[0]])


class RiskBudgetSerializer(serializers.Serializer[Any]):
    """One cap that covers a part of the order. The amounts are those that it covers."""

    category = serializers.CharField(
        allow_null=True, help_text="Its name. Null: the cap of the organisation, for everything."
    )
    cap = serializers.CharField()
    order = serializers.CharField(help_text="Of this order.")
    committed = serializers.CharField(help_text="Bought or approved in the month.")
    waiting = serializers.CharField(help_text="Of the other orders that wait for a decision.")
    total = serializers.CharField(help_text="The sum of the three.")


class RiskNumbersSerializer(serializers.Serializer[Any]):
    """What the check compared. A number that its kind of check does not have is null."""

    # UNIT_PRICE
    unit_cost = serializers.CharField(allow_null=True)
    typical_cost = serializers.CharField(
        allow_null=True, help_text="The median of the past purchases of the item."
    )
    change_percent = serializers.CharField(allow_null=True)
    purchases = serializers.IntegerField(
        allow_null=True,
        help_text="The past purchases: of the item, or from the supplier in NEW_SUPPLIER.",
    )
    history_days = serializers.IntegerField(allow_null=True)
    min_purchases = serializers.IntegerField(allow_null=True)
    above_medium_percent = serializers.CharField(allow_null=True)
    above_high_percent = serializers.CharField(allow_null=True)
    below_medium_percent = serializers.CharField(allow_null=True)
    # QUANTITY and DUPLICATE
    quantity = serializers.CharField(allow_null=True)
    # QUANTITY
    position = serializers.CharField(allow_null=True, help_text="In stock plus on order.")
    needed = serializers.CharField(allow_null=True, help_text="The need in the forecast.")
    stock_after = serializers.CharField(allow_null=True, help_text="The position plus the order.")
    times_needed = serializers.CharField(allow_null=True)
    medium_times = serializers.CharField(allow_null=True)
    high_times = serializers.CharField(allow_null=True)
    # NEW_SUPPLIER
    first_purchase = serializers.DateField(allow_null=True)
    # DUPLICATE and SPLIT_ORDER
    days = serializers.IntegerField(allow_null=True)
    # DUPLICATE
    tolerance_percent = serializers.CharField(allow_null=True)
    recent_orders = serializers.IntegerField(allow_null=True)
    other_quantity = serializers.CharField(
        allow_null=True, help_text="Of the most similar recent order."
    )
    other_date = serializers.DateField(allow_null=True)
    # SPLIT_ORDER
    limit = serializers.CharField(
        allow_null=True, help_text="What the orders to the supplier may reach together."
    )
    order_total = serializers.CharField(allow_null=True)
    other_orders = serializers.IntegerField(
        allow_null=True, help_text="Other orders to the supplier. Purchases of one day are one."
    )
    total = serializers.CharField(allow_null=True, help_text="This order and the others.")
    # BUDGET_CAP
    month = serializers.DateField(allow_null=True, help_text="Its first day.")
    budgets = RiskBudgetSerializer(
        many=True, allow_null=True, help_text="Every cap that covers a part of the order."
    )


class RiskCheckSerializer(serializers.ModelSerializer[RiskCheck]):
    proposal = serializers.IntegerField(source="proposal_id")
    line = serializers.IntegerField(
        source="line_id", allow_null=True, help_text="Null for a check of the whole order."
    )
    revision = serializers.IntegerField(help_text="The revision of the proposal that was checked.")
    item_sku = serializers.SerializerMethodField()
    item_name = serializers.SerializerMethodField()
    kind = serializers.ChoiceField(choices=RISK_KINDS)
    status = serializers.ChoiceField(choices=RISK_STATUSES)
    severity = serializers.ChoiceField(
        choices=RISK_SEVERITIES, allow_null=True, help_text="Null only when the check passed."
    )
    reason = serializers.ChoiceField(choices=RISK_REASONS)
    message = serializers.SerializerMethodField(help_text="The reason in words, with its numbers.")
    numbers = serializers.SerializerMethodField()

    class Meta:
        model = RiskCheck
        fields = [
            "id",
            "proposal",
            "revision",
            "line",
            "item_sku",
            "item_name",
            "kind",
            "status",
            "severity",
            "reason",
            "message",
            "rules_version",
            "numbers",
            "created_at",
        ]
        read_only_fields = fields

    def get_item_sku(self, check: RiskCheck) -> str | None:
        return check.line.item_sku if check.line else None

    def get_item_name(self, check: RiskCheck) -> str | None:
        return check.line.item_name if check.line else None

    def get_message(self, check: RiskCheck) -> str:
        return risk_message(check.reason, check.numbers)

    @extend_schema_field(RiskNumbersSerializer)
    def get_numbers(self, check: RiskCheck) -> dict[str, Any]:
        empty = dict.fromkeys(RiskNumbersSerializer().fields)
        return dict(RiskNumbersSerializer({**empty, **check.numbers}).data)
