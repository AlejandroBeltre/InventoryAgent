"""Purchase order proposals (FR-D3, FR-D4).

A `ProposalRun` turns one completed forecast run into proposals, once. It leaves:

* an `ItemPlan` for every active item: what the reorder policy said and why, with every number it
  used. An item that needs no order, or whose data does not allow one, has a plan too, so nothing is
  missing without a reason (NFR-1). A plan never changes; a database trigger refuses it.
* a `Proposal`, one draft purchase order, for every supplier that something is ordered from, with a
  `ProposalLine` for each item. The line keeps the quantity and the cost of the order, and its plan
  says where they came from.

`ItemPlan.source` says which rule made the plan. `services.generate` is the only writer.

Every proposal has its risk checks (FR-E1) in `RiskCheck`, written with it by `risk.py`.

A stored proposal and its lines change in two ways only, and every other write is refused here:

* `states.change_state` changes the state (FR-F1). The database refuses a move that is not in the
  table of states.py.
* `edits.edit_proposal` changes the contents. It voids an approval first (FR-F3), and the database
  refuses other contents in any state but `proposed`.

`decisions.py` says who may approve, reject, cancel or mark as ordered, and is the only way to do it
(FR-F2, FR-F7). `documents.py` makes the PDF of an approved order.

Lines and proposals are not deletable, by support either: they are the record of what was proposed.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, TypeVar

from catalog.models import Item, Supplier, SupplierPart
from catalog.quantities import positive_quantity, positive_quantity_check
from catalog.units import ALL_CODES, PACKAGING_CODES, choices_of
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone
from forecasts.models import Forecast, ForecastRun
from tenants.context import get_current_tenant
from tenants.exceptions import TenantScopingError
from tenants.models import (
    Currency,
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
    UnscopedTenantQuerySet,
)
from tenants.soft_delete import LIVE, SoftDeletableModel

from engine.policy import PolicyReason, PolicyStatus
from engine.risk import STATUS_OF_REASON, RiskKind, RiskReason, RiskSeverity, RiskStatus

CENT = Decimal("0.01")
REASON_LENGTH = 1000  # of an approval, a rejection or a cancellation
REFERENCE_LENGTH = 100  # of the order at the supplier


def line_amount(quantity: Decimal, unit_cost: Decimal) -> Decimal:
    """Rounded to cents, half up."""
    return (quantity * unit_cost).quantize(CENT, ROUND_HALF_UP)


class Source(models.TextChoices):
    FORECAST = "forecast", "forecast"
    MANUAL_RULE = "manual_rule", "manual_rule"  # a minimum and maximum set by a person (S4-08)


class Reason(models.TextChoices):
    """Why a plan has its status: the reasons of the engine, and those found before it runs."""

    BELOW_REORDER_POINT = (PolicyReason.BELOW_REORDER_POINT.value,) * 2
    ENOUGH_STOCK = (PolicyReason.ENOUGH_STOCK.value,) * 2
    NO_DEMAND_EXPECTED = (PolicyReason.NO_DEMAND_EXPECTED.value,) * 2
    NO_FORECAST = (PolicyReason.NO_FORECAST.value,) * 2
    FORECAST_TOO_SHORT = (PolicyReason.FORECAST_TOO_SHORT.value,) * 2
    STOCK_UNKNOWN = (PolicyReason.STOCK_UNKNOWN.value,) * 2
    STOCK_OUTDATED = (PolicyReason.STOCK_OUTDATED.value,) * 2
    FORECAST_FAILED = (PolicyReason.FORECAST_FAILED.value,) * 2
    # No sale and no stock record for too long, so the forecast took the silent weeks as zero sales.
    DATA_OUTDATED = "DATA_OUTDATED", "DATA_OUTDATED"
    NOT_IN_RUN = "NOT_IN_RUN", "NOT_IN_RUN"  # added or activated after the forecast run
    NO_SUPPLIER = "NO_SUPPLIER", "NO_SUPPLIER"  # no active part of an active supplier
    # More was taken out since the last count than it had.
    NEGATIVE_STOCK = "NEGATIVE_STOCK", "NEGATIVE_STOCK"
    BELOW_MINIMUM = "BELOW_MINIMUM", "BELOW_MINIMUM"  # of the manual rule
    # An unexpected error; the log has it.
    CALCULATION_FAILED = "CALCULATION_FAILED", "CALCULATION_FAILED"


STATUSES = [status.value for status in PolicyStatus]
WITH_NUMBERS = [PolicyStatus.ORDER.value, PolicyStatus.NO_ORDER.value]

RISK_KINDS = [kind.value for kind in RiskKind]
RISK_STATUSES = [status.value for status in RiskStatus]
RISK_SEVERITIES = [severity.value for severity in RiskSeverity]
RISK_REASONS = [reason.value for reason in RiskReason]


class ProposalRun(TenantOwnedModel):
    forecast_run = models.ForeignKey(
        ForecastRun, on_delete=models.PROTECT, related_name="proposal_runs"
    )
    as_of = models.DateField()  # the last day whose stock movements and orders were read

    total_items = models.PositiveIntegerField()  # the sum of the four below
    order_items = models.PositiveIntegerField()
    no_order_items = models.PositiveIntegerField()
    insufficient_items = models.PositiveIntegerField()
    failed_items = models.PositiveIntegerField()

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            # One set of proposals for each forecast run, so that asking twice cannot order twice.
            models.UniqueConstraint(
                fields=["tenant", "forecast_run"], name="uniq_proposalrun_forecast_run"
            ),
            models.CheckConstraint(
                condition=Q(
                    total_items=F("order_items")
                    + F("no_order_items")
                    + F("insufficient_items")
                    + F("failed_items")
                ),
                name="proposalrun_every_item_counted",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "-id"], name="proposalrun_recent_idx")]
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"proposal run {self.pk}"


class ItemPlan(SoftDeletableModel):
    run = models.ForeignKey(ProposalRun, on_delete=models.PROTECT, related_name="plans")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="plans")
    source = models.CharField(max_length=20, choices=Source.choices)
    status = models.CharField(max_length=30, choices=[(s, s) for s in STATUSES])
    reason = models.CharField(max_length=40, choices=Reason.choices)
    formula_version = models.CharField(max_length=40)
    # The version of the forecast: its row never changes and has the model and its parameters.
    forecast = models.ForeignKey(
        Forecast, null=True, on_delete=models.PROTECT, related_name="plans"
    )
    supplier_part = models.ForeignKey(
        SupplierPart, null=True, on_delete=models.PROTECT, related_name="plans"
    )
    # What the rule read and what it computed (planning.py has the keys). Quantities are strings,
    # exact to 3 decimals. `numbers` is empty when there was nothing to compute, never zero.
    inputs = models.JSONField()
    numbers = models.JSONField(default=dict)

    class Meta(SoftDeletableModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "run", "item"], condition=LIVE, name="uniq_itemplan_run_item"
            ),
            models.CheckConstraint(
                condition=Q(source__in=Source.values), name="itemplan_source_valid"
            ),
            models.CheckConstraint(
                condition=Q(reason__in=Reason.values), name="itemplan_reason_valid"
            ),
            models.CheckConstraint(
                condition=(Q(status__in=WITH_NUMBERS, supplier_part__isnull=False) & ~Q(numbers={}))
                | (Q(status__in=[s for s in STATUSES if s not in WITH_NUMBERS]) & Q(numbers={})),
                name="itemplan_numbers_only_when_planned",
            ),
            models.CheckConstraint(
                condition=~Q(status__in=WITH_NUMBERS, source=Source.FORECAST)
                | Q(forecast__isnull=False),
                name="itemplan_has_its_forecast",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "run", "status"], name="itemplan_run_idx"),
        ]
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"plan {self.pk} of item {self.item_id}"


class State(models.TextChoices):
    PROPOSED = "proposed", "proposed"
    APPROVED = "approved", "approved"
    REJECTED = "rejected", "rejected"
    EXPIRED = "expired", "expired"
    CANCELLED = "cancelled", "cancelled"
    ORDERED = "ordered", "ordered"


# Somebody approved it and that still counts.
WITH_APPROVAL = [State.APPROVED.value, State.ORDERED.value]


class DirectWriteForbidden(Exception):
    """Rows of an order are changed only by the module that checks and audits the change."""


_REFUSAL = "use proposals.states.change_state, proposals.edits or proposals.approvals"
_M = TypeVar("_M", bound=TenantOwnedModel)


class _ReadOnly:
    def update(self, **kwargs: Any) -> int:
        raise DirectWriteForbidden(_REFUSAL)

    def bulk_update(self, *args: Any, **kwargs: Any) -> int:
        raise DirectWriteForbidden(_REFUSAL)

    def delete(self) -> tuple[int, dict[str, int]]:
        raise DirectWriteForbidden("the rows of an order are never deleted")


class OrderQuerySet(_ReadOnly, TenantQuerySet[_M]):
    """Rows of the current tenant."""


class UnscopedOrderQuerySet(_ReadOnly, UnscopedTenantQuerySet[_M]):
    """Rows of every tenant. See TenantManager.all_tenants()."""


class OrderManager(TenantManager[_M]):
    def get_queryset(self) -> OrderQuerySet[_M]:
        tenant = get_current_tenant()
        return OrderQuerySet(self.model, using=self._db).filter(tenant_id=tenant.pk)

    def all_tenants(self) -> UnscopedOrderQuerySet[_M]:
        if hasattr(self, "instance"):
            raise TenantScopingError("all_tenants() on a related manager would ignore the relation")
        return UnscopedOrderQuerySet(self.model, using=self._db)

    def checked_write(self, pk: int, **values: Any) -> None:
        """For states.py, edits.py and risk.py only, which lock, check and audit.
        tests/test_proposal_states.py lists the modules that name it."""
        TenantQuerySet.update(self.get_queryset().filter(pk=pk), **values)


class OrderRecord(TenantOwnedModel):
    """Part of an order. It is inserted once, and then neither saved nor deleted directly."""

    objects: OrderManager[Any] = OrderManager()  # as in TenantOwnedModel

    class Meta(TenantOwnedModel.Meta):
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise DirectWriteForbidden(_REFUSAL)
        # Never an UPDATE, which Django tries first for an instance made with an existing id.
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise DirectWriteForbidden("the rows of an order are never deleted")


class Proposal(OrderRecord):
    run = models.ForeignKey(ProposalRun, on_delete=models.PROTECT, related_name="proposals")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="proposals")
    # As it was when the order was made. Show and print this one, never the name in the catalog.
    supplier_name = models.CharField(max_length=200)
    state = models.CharField(max_length=20, choices=State.choices, default=State.PROPOSED)
    # Null unless the proposal is approved or ordered. A voided or cancelled one has no date.
    approved_at = models.DateTimeField(null=True, editable=False)
    state_changed_at = models.DateTimeField(null=True, editable=False)  # null: never changed
    # The generation that cancelled it, if one did.
    replaced_by = models.ForeignKey(
        ProposalRun, null=True, editable=False, on_delete=models.PROTECT, related_name="replaced"
    )
    # Goes up with every edit (edits.py), and when the risk checks have another outcome at the
    # moment of an approval (risk.recheck_proposal). Those of an earlier revision do not count.
    revision = models.PositiveIntegerField(default=1, editable=False)
    # The currency of the tenant at that moment. Null when the tenant had chosen none.
    currency_code = models.CharField(  # noqa: DJ001
        max_length=3, choices=Currency.choices, null=True
    )
    # From this moment nobody can approve it (FR-F6). Set once: a database trigger refuses a change,
    # and an approval after it.
    expires_at = models.DateTimeField(editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "run", "supplier"], name="uniq_proposal_run_supplier"
            ),
            models.CheckConstraint(
                condition=Q(state__in=State.values), name="proposal_state_valid"
            ),
            models.CheckConstraint(
                condition=Q(state__in=WITH_APPROVAL, approved_at__isnull=False)
                | (~Q(state__in=WITH_APPROVAL) & Q(approved_at__isnull=True)),
                name="proposal_approved_at_with_approval",
            ),
            models.CheckConstraint(condition=~Q(supplier_name=""), name="proposal_supplier_named"),
        ]
        indexes = [models.Index(fields=["tenant", "state", "-id"], name="proposal_state_idx")]
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"proposal {self.pk}"

    def is_overdue(self) -> bool:
        """Whether its time to be approved has passed, also when the job has not expired it yet."""
        return self.expires_at <= timezone.now()

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self._state.adding and (self.state != State.PROPOSED or self.approved_at is not None):
            raise DirectWriteForbidden("a proposal starts as proposed")
        super().save(*args, **kwargs)


class ProposalLine(OrderRecord):
    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="lines")
    plan = models.ForeignKey(ItemPlan, on_delete=models.PROTECT, related_name="plan_lines")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="proposal_lines")
    supplier_part = models.ForeignKey(
        SupplierPart, on_delete=models.PROTECT, related_name="proposal_lines"
    )
    # What the item and the pack were when the line was written. The catalog may change them later,
    # and the order must not change with it: show and print these.
    item_sku = models.CharField(max_length=100)
    item_name = models.CharField(max_length=200)
    stock_unit = models.CharField(max_length=20, choices=choices_of(ALL_CODES))
    pack_size = positive_quantity()
    pack_unit = models.CharField(max_length=20, choices=choices_of(PACKAGING_CODES))

    quantity = positive_quantity()  # in stock units
    unit_cost = models.DecimalField(  # per stock unit
        max_digits=14, decimal_places=4, validators=[MinValueValidator(Decimal("0"))]
    )
    # {language: text}, from explanations.py. Of the planned quantity, also after an edit.
    explanation = models.JSONField()
    # An edit took it out of the order. It stays as a record and is not part of the contents.
    removed_at = models.DateTimeField(null=True, editable=False)

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "proposal", "item"], name="uniq_proposalline_item"
            ),
            models.UniqueConstraint(fields=["tenant", "plan"], name="uniq_proposalline_plan"),
            models.CheckConstraint(
                condition=positive_quantity_check("quantity"),
                name="proposalline_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_cost__gte=0), name="proposalline_unit_cost_gte_0"
            ),
            models.CheckConstraint(
                condition=positive_quantity_check("pack_size"),
                name="proposalline_pack_size_positive",
            ),
            models.CheckConstraint(
                condition=Q(stock_unit__in=ALL_CODES, pack_unit__in=PACKAGING_CODES),
                name="proposalline_units_known",
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"line {self.pk} of proposal {self.proposal_id}"

    @property
    def amount(self) -> Decimal:
        """A proposal's total is the sum of these."""
        return line_amount(self.quantity, self.unit_cost)


class ProposalEdit(OrderRecord):
    """Who made which revision of a proposal. An editor may not approve it (FR-F2)."""

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="edits")
    revision = models.PositiveIntegerField()  # the one that the edit made
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    edited_at = models.DateTimeField()

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "proposal", "revision"], name="uniq_proposaledit_revision"
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"revision {self.revision} of proposal {self.proposal_id}"


class Approval(OrderRecord):
    """One approval of one exact version of a proposal (FR-F3). See approvals.py.

    `content_hash` is of the contents that the approver saw. The row never changes, except that it
    is marked void once. A proposal is approved or ordered exactly while it has an approval that is
    not void: a database trigger checks that at the end of every transaction.

    A high-risk order is approved with a justification, any other with a reason (FR-F4).
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="approvals")
    content_hash = models.CharField(max_length=80)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField()
    reason = models.TextField(max_length=REASON_LENGTH)  # empty when there is a justification
    justification = models.TextField(max_length=REASON_LENGTH, default="")
    # The risk that was approved: its checks are the RiskCheck rows of this revision. The severity
    # is null when every check passed. An approval from before these columns has neither.
    revision = models.PositiveIntegerField(null=True)
    risk_severity = models.CharField(  # noqa: DJ001
        max_length=10, choices=[(s, s) for s in RISK_SEVERITIES], null=True
    )
    voided_at = models.DateTimeField(null=True, editable=False)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "proposal"],
                condition=Q(voided_at__isnull=True),
                name="uniq_approval_not_void",
            ),
            models.CheckConstraint(
                condition=Q(voided_at__isnull=True, voided_by__isnull=True)
                | Q(voided_at__isnull=False, voided_by__isnull=False),
                name="approval_voided_by_someone",
            ),
            models.CheckConstraint(
                condition=~Q(content_hash=""), name="approval_content_hash_not_empty"
            ),
            models.CheckConstraint(
                condition=Q(
                    risk_severity=RiskSeverity.HIGH.value,
                    # `= 'HIGH'` is unknown for null, which a check lets through.
                    risk_severity__isnull=False,
                    revision__isnull=False,
                    reason="",
                )
                & ~Q(justification="")
                | (
                    Q(risk_severity__isnull=True)
                    | Q(risk_severity=RiskSeverity.MEDIUM.value, revision__isnull=False)
                )
                & Q(justification="")
                & ~Q(reason=""),
                name="approval_high_risk_justified",
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"approval {self.pk} of proposal {self.proposal_id}"


class Rejection(OrderRecord):
    """Who rejected a proposal, when and why (FR-F2). It never changes: rejected is final.

    A trigger refuses an approval and a rejection by the creator or an editor of the proposal. At
    the end of every transaction another one checks that a proposal is rejected exactly while it has
    this record.
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="rejections")
    content_hash = models.CharField(max_length=80)  # of the contents that the person saw
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    rejected_at = models.DateTimeField()
    reason = models.TextField(max_length=REASON_LENGTH)

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "proposal"], name="uniq_rejection_proposal"),
            models.CheckConstraint(
                condition=~Q(content_hash="") & ~Q(reason=""), name="rejection_hash_and_reason"
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"rejection of proposal {self.proposal_id}"


class Cancellation(OrderRecord):
    """Who cancelled an approved or ordered proposal, when and why (S5-14). It never changes.

    A trigger refuses to cancel such a proposal without this record. One that a new generation
    replaced before anybody approved it has none: see Proposal.replaced_by.
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="cancellations")
    cancelled_from = models.CharField(max_length=20, choices=[(s, s) for s in WITH_APPROVAL])
    content_hash = models.CharField(max_length=80)  # of the contents that the person saw
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    cancelled_at = models.DateTimeField()
    reason = models.TextField(max_length=REASON_LENGTH)

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "proposal"], name="uniq_cancellation_proposal"
            ),
            models.CheckConstraint(
                condition=Q(cancelled_from__in=WITH_APPROVAL), name="cancellation_from_valid"
            ),
            models.CheckConstraint(
                condition=~Q(content_hash="") & ~Q(reason=""), name="cancellation_hash_and_reason"
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"cancellation of proposal {self.proposal_id}"


class Placement(OrderRecord):
    """A person placed the approved order with the supplier, outside of this system, and marked it
    as ordered with the reference of that order (FR-F7). It never changes."""

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="placements")
    order_reference = models.CharField(max_length=REFERENCE_LENGTH)
    content_hash = models.CharField(max_length=80)  # of the contents that the person saw
    placed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    placed_at = models.DateTimeField()  # when it was marked

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "proposal"], name="uniq_placement_proposal"),
            models.CheckConstraint(
                condition=~Q(content_hash="") & ~Q(order_reference=""),
                name="placement_hash_and_reference",
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"placement of proposal {self.proposal_id}"


class OrderDocument(OrderRecord):
    """A stored PDF of an approved or ordered proposal (FR-F7). See documents.py.

    The file is in ORDER_PDF_DIR and `sha256` says what must be in it. A row never changes. The
    latest one of an approval, state and language counts.
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="documents")
    approval = models.ForeignKey(Approval, on_delete=models.PROTECT, related_name="documents")
    state = models.CharField(max_length=20, choices=[(s, s) for s in WITH_APPROVAL])
    language = models.CharField(max_length=5)
    file_name = models.CharField(max_length=100)  # below ORDER_PDF_DIR, without any client text
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField()

    class Meta(OrderRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "file_name"], name="uniq_orderdocument_file"),
            models.CheckConstraint(
                condition=Q(state__in=WITH_APPROVAL), name="orderdocument_state_valid"
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"PDF {self.pk} of proposal {self.proposal_id}"


# The checks of the whole order. The others check one line.
ORDER_RISK_KINDS = [
    RiskKind.NEW_SUPPLIER.value,
    RiskKind.SPLIT_ORDER.value,
    RiskKind.BUDGET_CAP.value,
]
LINE_RISK_KINDS = [kind for kind in RISK_KINDS if kind not in ORDER_RISK_KINDS]


def _reasons_fit_status() -> Q:
    allowed = Q()
    for status in RISK_STATUSES:
        reasons = [reason.value for reason, fits in STATUS_OF_REASON.items() if fits == status]
        allowed |= Q(status=status, reason__in=reasons)
    return allowed


class RiskCheck(TenantOwnedModel):
    """The outcome of one risk check of a proposal, or of one of its lines (FR-E1, FR-E2).

    A check that passed has a row too, so a missing check cannot look like a passed one. `severity`
    is null only then. Only the rows of the current revision of the proposal count: an edit and an
    approval run the checks again (edits.py, decisions.py) and the earlier outcomes stay. A row
    never changes: a database trigger refuses it. The application's database role cannot
    delete one either (.github/scripts/db-grants.sql).
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.PROTECT, related_name="risk_checks")
    line = models.ForeignKey(
        ProposalLine, null=True, on_delete=models.PROTECT, related_name="risk_checks"
    )
    revision = models.PositiveIntegerField(default=1)  # of the proposal that was checked
    kind = models.CharField(max_length=30, choices=[(k, k) for k in RISK_KINDS])
    status = models.CharField(max_length=30, choices=[(s, s) for s in RISK_STATUSES])
    severity = models.CharField(  # noqa: DJ001
        max_length=10, choices=[(s, s) for s in RISK_SEVERITIES], null=True
    )
    reason = models.CharField(max_length=40, choices=[(r, r) for r in RISK_REASONS])
    rules_version = models.CharField(max_length=40)
    # What the check compared, with its limits (engine/risk.py has the keys). Decimals are strings.
    numbers = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "line", "revision", "kind"],
                condition=Q(line__isnull=False),
                name="uniq_riskcheck_line_kind",
            ),
            models.UniqueConstraint(
                fields=["tenant", "proposal", "revision", "kind"],
                condition=Q(line__isnull=True),
                name="uniq_riskcheck_proposal_kind",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=ORDER_RISK_KINDS, line__isnull=True)
                | Q(kind__in=LINE_RISK_KINDS, line__isnull=False),
                name="riskcheck_kind_fits_line",
            ),
            models.CheckConstraint(
                condition=Q(status=RiskStatus.PASSED.value, severity__isnull=True)
                | Q(
                    status__in=[s for s in RISK_STATUSES if s != RiskStatus.PASSED],
                    severity__in=RISK_SEVERITIES,
                    # `severity IN (...)` is unknown for null, which a check lets through.
                    severity__isnull=False,
                ),
                name="riskcheck_severity_unless_passed",
            ),
            models.CheckConstraint(
                condition=~Q(status=RiskStatus.FAILED.value)
                | Q(severity=RiskSeverity.HIGH.value, severity__isnull=False),
                name="riskcheck_failed_is_high",
            ),
            models.CheckConstraint(
                condition=_reasons_fit_status(), name="riskcheck_reason_fits_status"
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "proposal", "severity"], name="riskcheck_proposal_idx")
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.kind} check {self.pk} of proposal {self.proposal_id}"
