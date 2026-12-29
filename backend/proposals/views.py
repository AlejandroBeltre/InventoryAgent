"""REST endpoints of the purchase order proposals (FR-D3, FR-D4).

    POST proposal-runs/                        plan every active item from the current forecasts
    GET  proposal-runs/, proposal-runs/<id>/   what was generated, with counts
    GET  proposals/?run=<id>, proposals/<id>/  one draft purchase order per supplier
    POST proposals/<id>/approve/, .../reject/  decide on it (decisions.py has the rules)
    POST proposals/<id>/cancel/                cancel it after its approval
    POST proposals/<id>/edit/                  change quantities or remove lines before a decision
    POST proposals/<id>/mark-ordered/          a person placed it with the supplier
    GET  proposals/<id>/pdf/                   the approved order, to print
    GET  proposal-lines/?proposal=<id>         its lines, with explanation, inputs and versions
    GET  item-plans/?run=<id>&status=NO_ORDER  the outcome of every item, ordered or not
    GET  risk-checks/?proposal=<id>            what the risk checks found, passed ones included

Same rules as the catalog: the tenant comes from the caller, reads need Action.VIEW, another
tenant's id is a 404 like one that does not exist. Generating and editing need Action.CREATE_PO.
Approving and rejecting need Action.APPROVE_PO and a fresh MFA proof (FR-F5). Approving a high-risk
order needs Action.APPROVE_RISKY_PO and a justification as well (FR-F4). Cancelling needs
Action.CANCEL_PO and that proof too. Marking as ordered needs Action.PLACE_PO.
Nothing here contacts a supplier.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from accounts.permissions import require
from accounts.roles import Action
from accounts.step_up import FreshMfa, ensure_step_up
from catalog.api_errors import api_error
from catalog.filters import QueryFilter, parse_id_param
from catalog.services import InactiveReference
from catalog.views import CAN_VIEW, ListMixin, RetrieveMixin
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Round
from django.http import HttpResponse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from history.filters import choice_param
from history.services import DefaultLocationMissing
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from core.downloads import AnyAcceptNegotiation, file_response

from . import decisions, documents, services
from .approvals import ProposalChanged, WrongText
from .contents import content_hash
from .decisions import CancelRefusal, EditRefusal, OrderRefusal, Refusal
from .edits import NoLinesLeft, QuantityProblem, QuantityRule, UnknownLines
from .filters import parse_ordered, parse_waiting
from .formats import number_text
from .models import (
    RISK_KINDS,
    RISK_SEVERITIES,
    RISK_STATUSES,
    STATUSES,
    ItemPlan,
    Proposal,
    ProposalLine,
    ProposalRun,
    Reason,
    RiskCheck,
    Source,
    State,
)
from .risk import with_risk
from .serializers import (
    ApproveSerializer,
    CancelSerializer,
    EditSerializer,
    ItemPlanSerializer,
    MarkOrderedSerializer,
    ProposalDetailSerializer,
    ProposalLineSerializer,
    ProposalRunSerializer,
    ProposalSerializer,
    RejectSerializer,
    RiskCheckSerializer,
)
from .states import ApprovalMismatch

logger = logging.getLogger(__name__)

CAN_CREATE_PO = require(Action.CREATE_PO)
CAN_DECIDE = require(Action.APPROVE_PO)
CAN_CANCEL = require(Action.CANCEL_PO)
CAN_PLACE = require(Action.PLACE_PO)
PDF_TYPE = "application/pdf"

_CANCEL_REFUSALS: dict[str, tuple[int, Any]] = {
    CancelRefusal.NOT_APPROVED: (
        409,
        _("Only an approved or ordered purchase order can be cancelled."),
    ),
    CancelRefusal.ROLE: (
        403,
        _("Only a buyer or an administrator can cancel a purchase order."),
    ),
}
_ORDER_REFUSALS: dict[str, tuple[int, Any]] = {
    OrderRefusal.NOT_APPROVED: (
        409,
        _("This purchase order is not approved, so it cannot be printed or marked as ordered."),
    ),
    OrderRefusal.ALREADY_ORDERED: (409, _("This purchase order is already marked as ordered.")),
    OrderRefusal.ROLE: (
        403,
        _("Only a buyer or an administrator can mark a purchase order as ordered."),
    ),
    OrderRefusal.INACTIVE: (
        409,
        _(
            "The supplier, an item or a supplier part of this order was deactivated after the "
            "approval. Activate it again or cancel the order."
        ),
    ),
}
_DECISION_REFUSALS: dict[str, tuple[int, Any]] = {
    Refusal.DECIDED: (409, _("This proposal no longer waits for a decision.")),
    Refusal.EXPIRED: (
        409,
        _("This proposal expired. Generate new proposals to order these items."),
    ),
    Refusal.CREATOR: (
        403,
        _("You created this proposal, so you cannot approve or reject it."),
    ),
    Refusal.EDITOR: (403, _("You edited this proposal, so you cannot approve or reject it.")),
    Refusal.ROLE: (403, _("Only the Approver role can approve or reject a proposal.")),
    Refusal.INACTIVE: (
        409,
        _(
            "The supplier, an item or a supplier part of this order is no longer active, so the "
            "order cannot be approved. Activate it again or reject the proposal."
        ),
    ),
    Refusal.HIGH_RISK: (
        403,
        _(
            "This order is high risk. Only an approver with permission for high-risk orders can "
            "approve it."
        ),
    ),
}
_EDIT_REFUSALS: dict[str, tuple[int, Any]] = {
    EditRefusal.DECIDED: (
        409,
        _("This proposal no longer waits for a decision, so it cannot be edited."),
    ),
    EditRefusal.EXPIRED: _DECISION_REFUSALS[Refusal.EXPIRED],
    EditRefusal.ROLE: (403, _("Only a buyer or an administrator can edit a proposal.")),
}
_QUANTITY_MESSAGES = {
    QuantityRule.BELOW_MINIMUM: _(
        "This is under the minimum order of the supplier. The smallest quantity in whole packs is "
        "%(nearest)s."
    ),
    QuantityRule.NOT_WHOLE_PACKS: _(
        "The supplier sells whole packs only. The nearest quantity is %(nearest)s."
    ),
}
_BETWEEN_PACKS = _(
    "The supplier sells whole packs only. The nearest quantities are %(lower)s and %(upper)s."
)
_WRONG_TEXT = {
    ("justification", True): _(
        "This order is high risk. To approve it you must write a justification."
    ),
    ("justification", False): _("This order is not high risk. Send a reason, not a justification."),
    ("reason", True): _("This order is not high risk. Send a reason, not a justification."),
    ("reason", False): _("This order is high risk. Send a justification, not a reason."),
}
_APPROVE_ONLY = (Refusal.INACTIVE, Refusal.HIGH_RISK)
_DECISION_CONFLICTS: dict[type[Exception], tuple[str, Any]] = {
    ProposalChanged: (
        "proposal_changed",
        _("The proposal changed after you opened it. Look at the current version."),
    ),
    ApprovalMismatch: (
        "approval_mismatch",
        _("The contents of this order are not the ones that were approved."),
    ),
    decisions.RiskChanged: (
        "risk_changed",
        _("The risk checks have a new result. Look at it before you decide."),
    ),
    decisions.Busy: (
        "proposal_busy",
        _("Another change is in progress. Nothing was decided. Try again in a moment."),
    ),
}


def _decision_errors(
    *conflicts: type[Exception],
    never: tuple[Refusal | OrderRefusal, ...] = (),
    refusals: dict[str, tuple[int, Any]] = _DECISION_REFUSALS,
    mfa: bool = True,
) -> dict[int, OpenApiResponse]:
    codes: dict[int, list[str]] = {403: ["permission_denied"], 409: []}
    if mfa:
        codes[403].append("step_up_required")
    for reason, (status_code, _text) in refusals.items():
        if reason not in never:
            codes[status_code].append(str(reason))
    codes[409] += [_DECISION_CONFLICTS[kind][0] for kind in conflicts]
    return {
        status_code: OpenApiResponse({"$ref": "#/components/schemas/Error"}, ", ".join(names) + ".")
        for status_code, names in codes.items()
    }


def _quantity_error(line: int, problem: QuantityProblem) -> dict[str, Any]:
    texts = [number_text(quantity) for quantity in problem.nearest]
    if len(texts) == 2:
        message = _BETWEEN_PACKS % {"lower": texts[0], "upper": texts[1]}
    else:
        message = _QUANTITY_MESSAGES[problem.rule] % {"nearest": texts[0]}
    return {
        "line": line,
        "code": problem.rule.value,
        "message": message,
        "nearest": [f"{quantity:.3f}" for quantity in problem.nearest],
    }


_SEEN = {"content_hash": "seen_hash", "revision": "seen_revision", "state": "seen_state"}


@contextmanager
def _refusals_as_errors(refusals: dict[str, tuple[int, Any]]) -> Iterator[None]:
    try:
        yield
    except decisions.Refused as exc:
        status_code, message = refusals[exc.reason]
        raise api_error(exc.reason.value, message, status_code=status_code) from None
    except WrongText as exc:
        raise ValidationError({exc.field: [_WRONG_TEXT[exc.field, exc.missing]]}) from None
    except tuple(_DECISION_CONFLICTS) as exc:
        code, message = next(
            text for kind, text in _DECISION_CONFLICTS.items() if isinstance(exc, kind)
        )
        raise api_error(code, message, status_code=status.HTTP_409_CONFLICT) from None


_REFUSALS: dict[type[Exception], tuple[str, Any]] = {
    services.NoForecastRun: (
        "no_forecast_run",
        _("There is no completed forecast run. Run the forecast first."),
    ),
    services.ForecastRunOutdated: (
        "forecast_run_outdated",
        _("The latest forecast is from an earlier week. Run the forecast again."),
    ),
    services.AlreadyGenerated: (
        "proposals_already_generated",
        _("The latest forecast already has its proposals. Run the forecast again to get new ones."),
    ),
    DefaultLocationMissing: (
        "no_default_location",
        _("The organisation has no default location."),
    ),
    InactiveReference: (
        "data_changed",
        _("An item or a supplier was deactivated in the meantime. Try again."),
    ),
}


class ProposalRunViewSet(ListMixin, RetrieveMixin):
    """Each run turned one forecast run into proposals."""

    serializer_class = ProposalRunSerializer
    ordering_map = {"id": "id", "created_at": "created_at"}
    default_ordering = ["-id"]

    def get_queryset(self) -> Any:
        return ProposalRun.objects.all()

    def get_permissions(self) -> list[BasePermission]:
        return [CAN_VIEW() if self.request.method in SAFE_METHODS else CAN_CREATE_PO()]

    @extend_schema(
        request=None,
        responses={
            201: ProposalRunSerializer,
            409: OpenApiResponse(
                {"$ref": "#/components/schemas/Error"},
                ", ".join(code for code, _text in _REFUSALS.values()) + ".",
            ),
        },
    )
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Propose what to order, from the latest completed forecast run. All or nothing.

        The earlier proposals that nobody approved are cancelled."""
        try:
            run = services.generate(request.user)
        except tuple(_REFUSALS) as exc:
            code, message = next(text for kind, text in _REFUSALS.items() if isinstance(exc, kind))
            raise api_error(code, message, status_code=status.HTTP_409_CONFLICT) from None
        return Response(self.get_serializer(run).data, status.HTTP_201_CREATED)


class ProposalViewSet(ListMixin, RetrieveMixin):
    """Draft purchase orders, one per supplier and run. Nothing is sent to a supplier."""

    serializer_class = ProposalSerializer
    search_fields = ["supplier_name"]
    ordering_map = {
        "id": "id",
        "supplier_name": "supplier_name",
        "total": "total",
        "created_at": "created_at",
        "expires_at": "expires_at",
        "state_changed_at": "state_changed_at",
    }
    default_ordering = ["-id"]
    query_filters = {
        "run": QueryFilter("run_id", parse_id_param),
        "supplier": QueryFilter("supplier_id", parse_id_param),
        "state": QueryFilter("state", choice_param(tuple(State.values))),
        "waiting": QueryFilter("state__in", parse_waiting),
    }

    def get_queryset(self) -> Any:
        # PostgreSQL rounds a half away from zero, as ProposalLine.amount does.
        amount = Round(F("lines__quantity") * F("lines__unit_cost"), 2)
        current = Q(lines__removed_at__isnull=True)
        return (
            with_risk(Proposal.objects.all())
            .select_related("created_by")
            .annotate(
                line_count=Count("lines", filter=current),
                total=Sum(amount, filter=current),
            )
        )

    def get_serializer_class(self) -> Any:
        return ProposalSerializer if self.action == "list" else ProposalDetailSerializer

    def get_permissions(self) -> list[BasePermission]:
        if self.request.method in SAFE_METHODS:
            return super().get_permissions()
        if self.action == "edit":
            return [CAN_CREATE_PO()]
        if self.action == "mark_ordered":
            return [CAN_PLACE()]
        return [CAN_CANCEL() if self.action == "cancel" else CAN_DECIDE(), FreshMfa()]

    @extend_schema(
        request=ApproveSerializer,
        responses={
            200: ProposalDetailSerializer,
            **_decision_errors(ProposalChanged, decisions.RiskChanged, decisions.Busy),
        },
    )
    @action(detail=True, methods=["post"])
    def approve(self, request: Request, pk: str = "") -> Response:
        """Approve exactly what the caller saw. Nothing is sent to the supplier.

        With `risk_changed` the current risk checks are stored, and the proposal has a new
        `revision`: read both again. An order with the `risk_severity` HIGH needs an approver with
        permission for high-risk orders, and a `justification` in place of the `reason`. An order
        whose supplier, item or supplier part was deactivated is refused."""
        return self._decide(decisions.approve_proposal, ApproveSerializer)

    @extend_schema(
        request=RejectSerializer,
        responses={
            200: ProposalDetailSerializer,
            **_decision_errors(ProposalChanged, decisions.Busy, never=_APPROVE_ONLY),
        },
    )
    @action(detail=True, methods=["post"])
    def reject(self, request: Request, pk: str = "") -> Response:
        """Reject what the caller saw, for good."""
        return self._decide(decisions.reject_proposal, RejectSerializer)

    @extend_schema(
        request=CancelSerializer,
        responses={
            200: ProposalDetailSerializer,
            **_decision_errors(ProposalChanged, decisions.Busy, refusals=_CANCEL_REFUSALS),
        },
    )
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str = "") -> Response:
        """Cancel an approved or ordered purchase order, for good.

        It stops counting as on order, so its items can be proposed again. So does a purchase that
        names it, up to the quantity of the order. One that does not name it still counts until it
        is received. Nobody tells the supplier: when the order was placed, a person has to."""
        return self._decide(decisions.cancel_proposal, CancelSerializer, _CANCEL_REFUSALS)

    @extend_schema(
        request=EditSerializer,
        responses={
            200: ProposalDetailSerializer,
            400: OpenApiResponse(
                {"$ref": "#/components/schemas/Error"},
                "invalid_request, unknown_lines, no_lines_left, quantities_refused (see `lines`).",
            ),
            **_decision_errors(ProposalChanged, decisions.Busy, refusals=_EDIT_REFUSALS, mfa=False),
        },
    )
    @action(detail=True, methods=["post"])
    def edit(self, request: Request, pk: str = "") -> Response:
        """Change quantities or remove lines of a proposal that waits for a decision.

        Every risk check runs again, and the caller cannot approve or reject it afterwards. A
        removed line cannot be put back. A new quantity must be whole packs and at least the
        minimum order of the supplier: it is refused with the nearest ones, never rounded."""
        proposal = self.get_object()  # before the body, so that a foreign id is always a 404
        seen = self._valid(EditSerializer)
        try:
            with _refusals_as_errors(_EDIT_REFUSALS):
                decisions.revise_proposal(proposal.pk, actor=request.user, **seen)
        except decisions.QuantitiesRefused as exc:
            raise api_error(
                "quantities_refused",
                _("The supplier does not accept some of the quantities. Nothing was changed."),
                lines=[_quantity_error(*problem) for problem in sorted(exc.problems.items())],
            ) from None
        except NoLinesLeft:
            raise api_error(
                "no_lines_left",
                _(
                    "An order keeps at least one item. If you need none of them, ask an approver "
                    "to reject the proposal."
                ),
            ) from None
        except UnknownLines:
            raise api_error(
                "unknown_lines", _("The proposal does not have some of these lines.")
            ) from None
        return self.retrieve(request)

    @extend_schema(
        request=MarkOrderedSerializer,
        responses={
            200: ProposalDetailSerializer,
            **_decision_errors(
                ProposalChanged,
                ApprovalMismatch,
                decisions.Busy,
                refusals=_ORDER_REFUSALS,
                mfa=False,
            ),
        },
    )
    @action(detail=True, methods=["post"], url_path="mark-ordered")
    def mark_ordered(self, request: Request, pk: str = "") -> Response:
        """Record that a person placed the approved order with the supplier, and its reference.

        Nothing is sent to the supplier. The reference cannot be changed afterwards."""
        proposal = self.get_object()  # before the body, so that a foreign id is always a 404
        seen = self._valid(MarkOrderedSerializer)
        with _refusals_as_errors(_ORDER_REFUSALS):
            decisions.mark_ordered(proposal.pk, actor=request.user, **seen)
        return self.retrieve(request)

    @extend_schema(
        responses={
            (200, PDF_TYPE): OpenApiTypes.BINARY,
            **_decision_errors(
                ApprovalMismatch,
                decisions.Busy,
                never=(OrderRefusal.ALREADY_ORDERED,),
                refusals={k: v for k, v in _ORDER_REFUSALS.items() if k != OrderRefusal.ROLE},
                mfa=False,
            ),
            503: OpenApiResponse({"$ref": "#/components/schemas/Error"}, "order_pdf_unavailable."),
        }
    )
    @action(detail=True, methods=["get"], content_negotiation_class=AnyAcceptNegotiation)
    def pdf(self, request: Request, pk: str = "") -> HttpResponse:
        """The approved or ordered purchase order as a PDF, in the caller's language.

        It is made at the first request and stored. It does not go to the supplier: a person does
        that."""
        proposal = self.get_object()
        with _refusals_as_errors(_ORDER_REFUSALS):
            try:
                content = documents.order_pdf(proposal.pk, request.user)
            except documents.StorageFailed as exc:
                logger.error("no PDF of proposal %s: %s", proposal.pk, exc, exc_info=True)
                raise api_error(
                    "order_pdf_unavailable",
                    _("The PDF could not be stored or read. Try again later."),
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                ) from None
        name = gettext("purchase-order-%(number)s") % {"number": proposal.pk}
        return file_response(content, PDF_TYPE, f"{name}.pdf")

    def _decide(
        self,
        decide: Callable[..., None],
        body: type[RejectSerializer],
        refusals: dict[str, tuple[int, Any]] = _DECISION_REFUSALS,
    ) -> Response:
        request = self.request
        proposal = self.get_object()
        seen = self._valid(body)
        with _refusals_as_errors(refusals):
            decide(
                proposal.pk, actor=request.user, check_mfa=lambda: ensure_step_up(request), **seen
            )
        return self.retrieve(request)

    def _valid(self, body: type[Any]) -> dict[str, Any]:
        """The body, with what the person saw under the names of decisions.py."""
        data = body(data=self.request.data)
        data.is_valid(raise_exception=True)
        seen = dict(data.validated_data)
        for name, seen_name in _SEEN.items():
            if name in seen:
                seen[seen_name] = seen.pop(name)
        return seen

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        # The hash is read before what is shown with it. After an edit in between, the approval of
        # that hash is refused. The other way round it would approve contents that were never shown.
        seen = content_hash(self.get_object().pk)
        proposal = self.get_object()
        proposal.content_hash = seen
        return Response(self.get_serializer(proposal).data)


class ProposalLineViewSet(ListMixin):
    """The lines of the proposals. Filter by `proposal`."""

    serializer_class = ProposalLineSerializer
    search_fields = ["item_sku", "item_name"]
    ordering_map = {"id": "id", "item_sku": "item_sku", "quantity": "quantity"}
    default_ordering = ["id"]
    query_filters = {
        "proposal": QueryFilter("proposal_id", parse_id_param),
        "item": QueryFilter("item_id", parse_id_param),
    }

    def get_queryset(self) -> Any:
        return ProposalLine.objects.filter(removed_at__isnull=True).select_related(
            "proposal", "plan__item"
        )


class ItemPlanViewSet(ListMixin):
    """What was decided for every item, also when nothing is ordered. Filter by `run`."""

    serializer_class = ItemPlanSerializer
    search_fields = ["item__sku", "item__name"]
    ordering_map = {"id": "id", "item_sku": "item__sku", "status": "status", "reason": "reason"}
    default_ordering = ["-id"]
    query_filters = {
        "run": QueryFilter("run_id", parse_id_param),
        "item": QueryFilter("item_id", parse_id_param),
        "source": QueryFilter("source", choice_param(tuple(Source.values))),
        "status": QueryFilter("status", choice_param(tuple(STATUSES))),
        "ordered": QueryFilter("status__in", parse_ordered),
        "reason": QueryFilter("reason", choice_param(tuple(Reason.values))),
    }

    def get_queryset(self) -> Any:
        return ItemPlan.objects.select_related("item")


class RiskCheckViewSet(ListMixin):
    """The outcome of every risk check of the current contents. Filter by `proposal`. A flag is one
    with a severity."""

    serializer_class = RiskCheckSerializer
    ordering_map = {"id": "id", "kind": "kind"}
    default_ordering = ["id"]
    query_filters = {
        "proposal": QueryFilter("proposal_id", parse_id_param),
        "line": QueryFilter("line_id", parse_id_param),
        "kind": QueryFilter("kind", choice_param(tuple(RISK_KINDS))),
        "status": QueryFilter("status", choice_param(tuple(RISK_STATUSES))),
        "severity": QueryFilter("severity", choice_param(tuple(RISK_SEVERITIES))),
    }

    def get_queryset(self) -> Any:
        return RiskCheck.objects.filter(revision=F("proposal__revision")).select_related("line")
