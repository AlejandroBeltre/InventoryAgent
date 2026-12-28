"""REST endpoints of the forecast runs (FR-C2, NFR-1).

    POST forecast-runs/                       start a run for every active item
    GET  forecast-runs/, forecast-runs/<id>/  the runs with their status and counts
    GET  forecast-runs/?completed=true        the runs that have the outcome of every item
    GET  forecast-runs/<id>/tier-report/      items per tier and the data they lack (FR-C5)
    GET  forecast-runs/<id>/tier-report/csv/  the same per item, as a CSV file
    GET  forecasts/?run=<id>&status=FAILED    the outcome of each item
    GET  forecasts/<id>/                      one outcome with the weekly sales behind it

Same rules as the catalog: the tenant comes from the caller, reads need Action.VIEW and the start
needs Action.EDIT_DATA, another tenant's id is a 404 like one that does not exist.
"""

from __future__ import annotations

from typing import Any

from catalog.api_errors import api_error
from catalog.filters import QueryFilter, parse_id_param
from catalog.views import ListMixin, RetrieveMixin
from django.http import HttpResponse
from django.utils.translation import gettext_lazy as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from history.filters import choice_param
from kombu.exceptions import OperationalError
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from core.downloads import CSV_TYPE, AnyAcceptNegotiation, file_response
from engine.forecasting import ForecastStatus
from engine.tiers import Tier, TierStatus

from . import runs, tasks, tier_report
from .filters import parse_completed
from .messages import RUN_MESSAGES
from .models import COMPLETED, Forecast, ForecastRun, RunError, RunStatus
from .serializers import (
    ForecastDetailSerializer,
    ForecastRunSerializer,
    ForecastSerializer,
    TierReportSerializer,
)

ERROR = {"$ref": "#/components/schemas/Error"}


NOT_COMPLETED = OpenApiResponse(ERROR, "forecast_run_not_completed.")


class ForecastRunViewSet(ListMixin, RetrieveMixin):
    """Forecast runs. A tenant has at most one that is queued or running."""

    serializer_class = ForecastRunSerializer
    search_fields = ["status"]
    ordering_map = {"id": "id", "created_at": "created_at", "status": "status"}
    default_ordering = ["-id"]
    query_filters = {
        "status": QueryFilter("status", choice_param(tuple(RunStatus.values))),
        "completed": QueryFilter("status__in", parse_completed),
    }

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

    def _completed_run(self) -> ForecastRun:
        run: ForecastRun = self.get_object()
        if run.status not in COMPLETED:
            raise api_error(
                "forecast_run_not_completed",
                _("This forecast run has no report, because it did not complete."),
                status_code=status.HTTP_409_CONFLICT,
            )
        return run

    @extend_schema(responses={200: TierReportSerializer, 409: NOT_COMPLETED})
    @action(detail=True, methods=["get"], url_path="tier-report")
    def tier_report(self, request: Request, pk: str = "") -> Response:
        """How many active items are at each tier, and what data would raise them."""
        report = tier_report.summary(self._completed_run())
        return Response(TierReportSerializer(report).data)

    @extend_schema(responses={(200, CSV_TYPE): OpenApiTypes.BINARY, 409: NOT_COMPLETED})
    @action(
        detail=True,
        methods=["get"],
        url_path="tier-report/csv",
        content_negotiation_class=AnyAcceptNegotiation,
    )
    def tier_report_csv(self, request: Request, pk: str = "") -> HttpResponse:
        """One row per active item with its tier and what would raise it, in the caller's
        language."""
        run = self._completed_run()
        name = f"tier-report-{run.data_cutoff.isoformat()}.csv"
        return file_response(tier_report.csv_report(run), CSV_TYPE, name)


class ForecastViewSet(ListMixin, RetrieveMixin):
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
        "tier": QueryFilter("tier", choice_param(tuple(str(t.value) for t in Tier))),
        "tier_status": QueryFilter("tier_status", choice_param(tuple(s.value for s in TierStatus))),
    }

    def get_queryset(self) -> Any:
        forecasts = Forecast.objects.select_related("item")
        # `inputs` is the whole weekly series, and only the detail shows it.
        return forecasts if self.action == "retrieve" else forecasts.defer("inputs")

    def get_serializer_class(self) -> Any:
        return ForecastDetailSerializer if self.action == "retrieve" else ForecastSerializer
