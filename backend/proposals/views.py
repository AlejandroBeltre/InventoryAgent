"""REST endpoints of the purchase order proposals (FR-D3, FR-D4).

    POST proposal-runs/                        plan every active item from the current forecasts
    GET  proposal-runs/, proposal-runs/<id>/   what was generated, with counts
    GET  proposals/?run=<id>, proposals/<id>/  one draft purchase order per supplier
    GET  proposal-lines/?proposal=<id>         its lines, with explanation, inputs and versions
    GET  item-plans/?run=<id>&status=NO_ORDER  the outcome of every item, ordered or not
    GET  risk-checks/?proposal=<id>            what the risk checks found, passed ones included

Same rules as the catalog: the tenant comes from the caller, reads need Action.VIEW, another
tenant's id is a 404 like one that does not exist. Generating needs Action.CREATE_PO.
"""

from __future__ import annotations

from typing import Any

from accounts.permissions import require
from accounts.roles import Action
from catalog.api_errors import api_error
from catalog.filters import QueryFilter, parse_id_param
from catalog.services import InactiveReference
from catalog.views import CAN_VIEW, ListMixin, RetrieveMixin
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Round
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from history.filters import choice_param
from history.services import DefaultLocationMissing
from rest_framework import status
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from . import services
from .contents import content_hash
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
    ItemPlanSerializer,
    ProposalDetailSerializer,
    ProposalLineSerializer,
    ProposalRunSerializer,
    ProposalSerializer,
    RiskCheckSerializer,
)

CAN_CREATE_PO = require(Action.CREATE_PO)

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
    search_fields = ["supplier__name"]
    ordering_map = {
        "id": "id",
        "supplier_name": "supplier__name",
        "total": "total",
        "created_at": "created_at",
    }
    default_ordering = ["-id"]
    query_filters = {
        "run": QueryFilter("run_id", parse_id_param),
        "supplier": QueryFilter("supplier_id", parse_id_param),
        "state": QueryFilter("state", choice_param(tuple(State.values))),
    }

    def get_queryset(self) -> Any:
        # PostgreSQL rounds a half away from zero, as ProposalLine.amount does.
        amount = Round(F("lines__quantity") * F("lines__unit_cost"), 2)
        current = Q(lines__removed_at__isnull=True)
        return (
            with_risk(Proposal.objects.all())
            .select_related("supplier")
            .annotate(
                line_count=Count("lines", filter=current),
                total=Sum(amount, filter=current),
            )
        )

    def get_serializer_class(self) -> Any:
        return ProposalDetailSerializer if self.action == "retrieve" else ProposalSerializer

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
    search_fields = ["item__sku", "item__name"]
    ordering_map = {"id": "id", "item_sku": "item__sku", "quantity": "quantity"}
    default_ordering = ["id"]
    query_filters = {
        "proposal": QueryFilter("proposal_id", parse_id_param),
        "item": QueryFilter("item_id", parse_id_param),
    }

    def get_queryset(self) -> Any:
        return ProposalLine.objects.filter(removed_at__isnull=True).select_related(
            "proposal", "item", "plan__item"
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
        return RiskCheck.objects.filter(revision=F("proposal__revision")).select_related(
            "line__item"
        )
