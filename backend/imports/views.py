"""REST endpoints of the CSV and Excel import (FR-B3, FR-G1).

    GET  imports/options/                the limits and the columns of each template
    GET  imports/templates/<entity>/     download a template (?type=csv|xlsx&language=en|es)
    POST imports/?entity=<entity>        upload a file (raw body), which starts its check
    GET  imports/, imports/<id>/         the jobs; the detail adds the preview
    POST imports/<id>/commit/            import the valid rows
    POST imports/<id>/cancel/            drop a job that was not committed
    GET  imports/<id>/error-report/      the rejected rows as CSV
    GET  import-errors/?job=<id>         the rejected rows, paginated

Same rules as the catalog: the tenant comes from the caller, reads need Action.VIEW and writes
Action.EDIT_DATA, another tenant's id is a 404 like one that does not exist.
"""

from __future__ import annotations

import math
from typing import Any
from urllib.parse import unquote

from catalog.api_errors import ApiError, api_error
from catalog.filters import QueryFilter, parse_id_param
from catalog.serializers import StrictCharField
from catalog.views import CAN_VIEW, ListMixin, RetrieveMixin
from django.conf import settings
from django.http import HttpResponse
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from history.filters import choice_param
from kombu.exceptions import OperationalError
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.negotiation import BaseContentNegotiation
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from tenants.api import TenantAPIView

from . import services, tasks, templates
from .entities import COLUMNS
from .models import Entity, FileFormat, ImportJob, ImportRowError, Status
from .parsers import ImportFileParser, RawFile
from .report import error_report
from .serializers import (
    ImportJobDetailSerializer,
    ImportJobSerializer,
    ImportOptionsSerializer,
    ImportRowErrorSerializer,
)

FILE_NAME_HEADER = "X-File-Name"
FILE_NAME_MAX = 255
CSV_TYPE = "text/csv"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP_MAGIC = b"PK\x03\x04"

REFUSALS = {
    "too_many_open_imports": _(
        "Too many imports are open. Finish or cancel one before you upload another file."
    ),
    "too_many_working_imports": _(
        "Too many imports are being processed. Wait until one ends, then try again."
    ),
    "import_not_ready": _("This import cannot be started in its current state."),
    "no_valid_rows": _("The file has no valid rows to import."),
    "import_not_cancellable": _("This import can no longer be cancelled."),
}


def error(description: str) -> OpenApiResponse:
    """A response with the project's Error body (see core.openapi.ERROR_SCHEMA)."""
    return OpenApiResponse({"$ref": "#/components/schemas/Error"}, description)


class AnyAcceptNegotiation(BaseContentNegotiation):
    """A download answers with its file, and its errors with JSON, whatever Accept asks for."""

    def select_parser(self, request: Request, parsers: Any) -> Any:
        return parsers[0] if parsers else None

    def select_renderer(
        self, request: Request, renderers: Any, format_suffix: str | None = None
    ) -> Any:
        return renderers[0], renderers[0].media_type


def _file_response(content: bytes, content_type: str, name: str) -> HttpResponse:
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response


def _query_choice(request: Request, param: str, allowed: tuple[str, ...], default: str = "") -> str:
    raw = request.query_params.get(param, default)
    if raw not in allowed:
        raise api_error(
            "invalid_parameter",
            _("The parameter %(param)s must be one of: %(allowed)s.")
            % {"param": param, "allowed": ", ".join(allowed)},
            param=param,
        )
    return raw


def _refuse_unknown_params(request: Request, *allowed: str) -> None:
    unknown = sorted(set(request.query_params) - set(allowed))
    if unknown:
        raise api_error(
            "unknown_parameter",
            _("Unknown query parameter: %(param)s.") % {"param": unknown[0]},
            param=unknown[0],
        )


def _file_name(request: Request) -> str:
    """The X-File-Name header: the name, percent-encoded as UTF-8 (encodeURIComponent)."""
    try:
        name = unquote(request.headers.get(FILE_NAME_HEADER, ""), errors="strict")
        StrictCharField(max_length=FILE_NAME_MAX).run_validation(name)
    except (UnicodeDecodeError, serializers.ValidationError):
        name = ""
    if not name or "/" in name or "\\" in name:
        raise api_error(
            "invalid_file_name",
            _("Send the file name in the %(header)s header.") % {"header": FILE_NAME_HEADER},
        )
    return name


def _file_format(name: str, content: bytes) -> FileFormat:
    """From the extension, confirmed by the content: an .xls renamed to .xlsx is refused."""
    zipped = content.startswith(ZIP_MAGIC)
    lowered = name.lower()
    if lowered.endswith(".csv") and not zipped:
        return FileFormat.CSV
    if lowered.endswith(".xlsx") and zipped:
        return FileFormat.XLSX
    raise api_error("wrong_type", _("Only .csv and .xlsx files are accepted."))


def _refusal(exc: services.NotAllowedNow) -> Exception:
    return api_error(exc.code, REFUSALS[exc.code], status_code=status.HTTP_409_CONFLICT)


def _too_many_uploads(exc: services.TooManyUploads) -> Exception:
    return ApiError(
        "too_many_uploads",
        _(
            "Your organisation uploaded %(limit)s files in one hour, which is the maximum. "
            "Try again in %(minutes)s min."
        )
        % {
            "limit": settings.IMPORT_MAX_UPLOADS_PER_HOUR,
            "minutes": math.ceil(exc.retry_after / 60),
        },
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        extra={"retry_after": exc.retry_after},
        headers={"Retry-After": str(exc.retry_after)},
    )


def _refuse_removed(job: ImportJob) -> None:
    if job.errors_removed:
        raise api_error(
            "import_details_removed",
            _("The rejected rows of this import were removed. They are kept for %(days)s days.")
            % {"days": settings.IMPORT_DETAILS_RETENTION_DAYS},
            status_code=status.HTTP_410_GONE,
        )


class ImportViewSet(ListMixin, RetrieveMixin):
    """Import jobs."""

    parser_classes = [ImportFileParser]
    serializer_class = ImportJobSerializer
    search_fields = ["file_name"]
    ordering_map = {
        "id": "id",
        "created_at": "created_at",
        "entity": "entity",
        "file_name": "file_name",
        "status": "status",
    }
    default_ordering = ["-id"]
    query_filters = {
        "entity": QueryFilter("entity", choice_param(tuple(Entity.values))),
        "status": QueryFilter("status", choice_param(tuple(Status.values))),
    }

    def get_queryset(self) -> Any:
        return ImportJob.objects.all()

    def get_serializer_class(self) -> Any:
        return ImportJobSerializer if self.action == "list" else ImportJobDetailSerializer

    def _start(self, task: Any, job: ImportJob) -> None:
        """Hand the job to a worker. If the queue is down, the job fails here and now."""
        try:
            task.delay(job.pk, tenant_id=job.tenant_id)
        except OperationalError:
            services.fail(job, "queue_unavailable")
            raise api_error(
                "queue_unavailable",
                _("The import could not be started. No rows were imported."),
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from None

    def _job_response(self, job: ImportJob, status_code: int) -> Response:
        return Response(
            ImportJobDetailSerializer(self.get_queryset().get(pk=job.pk)).data, status_code
        )

    @extend_schema(
        request={"application/octet-stream": OpenApiTypes.BINARY},
        parameters=[
            OpenApiParameter("entity", str, required=True, enum=Entity.values),
            OpenApiParameter(
                FILE_NAME_HEADER,
                str,
                OpenApiParameter.HEADER,
                required=True,
                description="The file name with its extension, percent-encoded as UTF-8.",
            ),
        ],
        responses={
            201: ImportJobDetailSerializer,
            400: error("wrong_type, empty_file, upload_failed, invalid_file_name or a parameter."),
            409: error("too_many_open_imports or too_many_working_imports."),
            413: error("file_too_large."),
            429: error("too_many_uploads; see retry_after."),
            503: error("queue_unavailable."),
        },
        description=(
            "Upload a CSV or XLSX file as the raw request body and start its check. "
            "Problems found while reading the file end the job in `failed`."
        ),
    )
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        _refuse_unknown_params(request, "entity")
        entity = Entity(_query_choice(request, "entity", tuple(Entity.values)))
        name = _file_name(request)
        body = request.data
        if not isinstance(body, RawFile) or not body.content:
            raise api_error("empty_file", _("The file is empty."))
        file_format = _file_format(name, body.content)
        try:
            job = services.create_job(
                user=request.user,
                entity=entity,
                file_name=name,
                file_format=file_format,
                content=body.content,
            )
        except services.NotAllowedNow as exc:
            raise _refusal(exc) from None
        except services.TooManyUploads as exc:
            raise _too_many_uploads(exc) from None
        self._start(tasks.check_import, job)
        return self._job_response(job, status.HTTP_201_CREATED)

    @extend_schema(
        request=None,
        responses={
            202: ImportJobDetailSerializer,
            409: error("import_not_ready, no_valid_rows or too_many_working_imports."),
        },
    )
    @action(detail=True, methods=["post"])
    def commit(self, request: Request, pk: str = "") -> Response:
        """Import the valid rows of a checked file, all or none, in the background."""
        job = self.get_object()
        try:
            services.request_commit(job, request.user)
        except services.NotAllowedNow as exc:
            raise _refusal(exc) from None
        self._start(tasks.commit_import, job)
        return self._job_response(job, status.HTTP_202_ACCEPTED)

    @extend_schema(
        request=None,
        responses={
            200: ImportJobDetailSerializer,
            409: error("import_not_cancellable."),
        },
    )
    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, pk: str = "") -> Response:
        """Drop an import that was not committed, or a failed one that could be retried."""
        job = self.get_object()
        try:
            services.cancel(job, request.user)
        except services.NotAllowedNow as exc:
            raise _refusal(exc) from None
        return self._job_response(job, status.HTTP_200_OK)

    @extend_schema(
        responses={
            (200, CSV_TYPE): OpenApiTypes.BINARY,
            410: error("import_details_removed."),
        }
    )
    @action(
        detail=True,
        methods=["get"],
        url_path="error-report",
        content_negotiation_class=AnyAcceptNegotiation,
    )
    def error_report(self, request: Request, pk: str = "") -> HttpResponse:
        """The rejected rows as a CSV file, in the caller's language."""
        job = self.get_object()
        report = error_report(job)
        job.refresh_from_db()  # after the rows were read: they may have been removed meanwhile
        _refuse_removed(job)
        return _file_response(report, CSV_TYPE, f"import-{job.pk}-errors.csv")


class ImportErrorViewSet(ListMixin):
    """Why rows were rejected, one entry per reason. Filter by `job`."""

    serializer_class = ImportRowErrorSerializer
    search_fields = ["value", "code"]
    ordering_map = {"id": "id", "row": "row", "column": "column", "code": "code"}
    default_ordering = ["id"]
    query_filters = {"job": QueryFilter("job_id", parse_id_param)}

    def get_queryset(self) -> Any:
        return ImportRowError.objects.select_related("job")

    @extend_schema(
        responses={
            200: ImportRowErrorSerializer(many=True),
            410: error("import_details_removed, when `job` names such an import."),
        }
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        response = super().list(request, *args, **kwargs)
        if "job" in request.query_params:  # valid: the list was filtered by it
            job = ImportJob.objects.filter(pk=request.query_params["job"]).first()
            if job is not None:
                _refuse_removed(job)
        return response


class ImportOptionsView(TenantAPIView):
    """The upload limits and the template columns, in the request language."""

    renderer_classes = [JSONRenderer]
    permission_classes = [CAN_VIEW]

    @extend_schema(responses={200: ImportOptionsSerializer})
    def get(self, request: Request) -> Response:
        return Response(
            {
                "max_file_bytes": settings.IMPORT_MAX_FILE_BYTES,
                "max_rows": settings.IMPORT_MAX_ROWS,
                "templates": [
                    {
                        "entity": entity.value,
                        "columns": [
                            {
                                "key": column.key,
                                "label": column.label(),
                                "required": column.required,
                                "hint": column.hint(),
                            }
                            for column in columns
                        ],
                    }
                    for entity, columns in COLUMNS.items()
                ],
            }
        )


class ImportTemplateView(TenantAPIView):
    """Download the template of one entity."""

    renderer_classes = [JSONRenderer]
    permission_classes = [CAN_VIEW]
    content_negotiation_class = AnyAcceptNegotiation

    @extend_schema(
        parameters=[
            OpenApiParameter("entity", str, OpenApiParameter.PATH, enum=Entity.values),
            OpenApiParameter("type", str, enum=FileFormat.values, default="csv"),
            OpenApiParameter(
                "language",
                str,
                enum=[code for code, _name in settings.LANGUAGES],
                description="Language of the headers. Default: the caller's.",
            ),
        ],
        responses={
            (200, CSV_TYPE): OpenApiTypes.BINARY,
            (200, XLSX_TYPE): OpenApiTypes.BINARY,
        },
    )
    def get(self, request: Request, entity: str) -> HttpResponse:
        _refuse_unknown_params(request, "type", "language")
        if entity not in Entity.values:
            raise api_error(
                "not_found", _("The object was not found."), status_code=status.HTTP_404_NOT_FOUND
            )
        languages = tuple(code for code, _name in settings.LANGUAGES)
        language = _query_choice(request, "language", languages, translation.get_language() or "")
        file_type = _query_choice(request, "type", tuple(FileFormat.values), "csv")
        name = f"{entity}-{language}.{file_type}"
        with translation.override(language):
            if file_type == "csv":
                return _file_response(templates.csv_template(Entity(entity)), CSV_TYPE, name)
            return _file_response(templates.xlsx_template(Entity(entity)), XLSX_TYPE, name)
