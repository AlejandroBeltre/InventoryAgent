"""REST endpoints of the forecast runs (FR-C2, NFR-1).

    POST forecast-runs/                       start a run for every active item
    GET  forecast-runs/, forecast-runs/<id>/  the runs with their status and counts
    GET  forecasts/?run=<id>&status=FAILED    the outcome of each item

Same rules as the catalog: the tenant comes from the caller, reads need Action.VIEW and the start
needs Action.EDIT_DATA, another tenant's id is a 404 like one that does not exist.
"""

from __future__ import annotations

from typing import Any

from catalog.api_errors import api_error
from catalog.filters import QueryFilter, parse_id_param
from catalog.views import ListMixin, RetrieveMixin
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiResponse, extend_schema
from history.filters import choice_param
from kombu.exceptions import OperationalError
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from engine.forecasting import ForecastStatus
from engine.tiers import TierStatus

from . import runs, tasks
from .messages import RUN_MESSAGES
from .models import Forecast, ForecastRun, RunError, RunStatus
from .serializers import ForecastRunSerializer, ForecastSerializer

ERROR = {"$ref": "#/components/schemas/Error"}


class ForecastRunViewSet(ListMixin, RetrieveMixin):
    """Forecast runs. A tenant has at most one that is queued or running."""

    serializer_class = ForecastRunSerializer
    search_fields = ["status"]
    ordering_map = {"id": "id", "created_at": "created_at", "status": "status"}
    default_ordering = ["-id"]
    query_filters = {"status": QueryFilter("status", choice_param(tuple(RunStatus.values)))}

    def get_queryset(self) -> Any:
        return ForecastRun.objects.all()

    @extend_schema(
        request=None,
        responses={
            202: ForecastRunSerializer,
            409: OpenApiResponse(ERROR, "forecast_run_in_progress."),
            503: OpenApiResponse(ERROR, "queue_unavailable."),
        },
    )
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Forecast every active item in the background, with the data up to yesterday."""
        try:
            run = runs.create_run(request.user)
        except runs.RunInProgress:
            raise api_error(
                "forecast_run_in_progress",
                _("A forecast run is already in progress. Wait until it ends."),
                status_code=status.HTTP_409_CONFLICT,
            ) from None
        try:
            tasks.run_forecasts.delay(run.pk, tenant_id=run.tenant_id)
        except OperationalError:
            runs.fail(run, RunError.QUEUE_UNAVAILABLE)
            raise api_error(
                "queue_unavailable",
                RUN_MESSAGES[RunError.QUEUE_UNAVAILABLE],
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from None
        run.refresh_from_db()
        return Response(self.get_serializer(run).data, status.HTTP_202_ACCEPTED)


class ForecastViewSet(ListMixin):
    """What each item got: a forecast, or the reason why it has none. Filter by `run`."""

    serializer_class = ForecastSerializer
    search_fields = ["item__sku", "item__name"]
    ordering_map = {
        "id": "id",
        "item_sku": "item__sku",
        "status": "status",
        "tier": "tier",
        "created_at": "created_at",
    }
    default_ordering = ["-id"]
    query_filters = {
        "run": QueryFilter("run_id", parse_id_param),
        "item": QueryFilter("item_id", parse_id_param),
        "status": QueryFilter("status", choice_param(tuple(s.value for s in ForecastStatus))),
        "tier_status": QueryFilter("tier_status", choice_param(tuple(s.value for s in TierStatus))),
    }

    def get_queryset(self) -> Any:
        # `inputs` is the whole weekly series, and no response shows it.
        return Forecast.objects.select_related("item").defer("inputs")
