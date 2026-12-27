"""Response bodies of the import API. Every message is rendered in the caller's language."""

from __future__ import annotations

from functools import cache
from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from . import services
from .entities import COLUMNS
from .messages import JOB_MESSAGES, ROW_MESSAGES, WARNING_MESSAGES, render
from .models import Entity, ImportJob, ImportRowError, Status


@cache
def _columns_by_key(entity: str) -> dict[str, Any]:
    return {column.key: column for column in COLUMNS[Entity(entity)]}


def column_label(entity: str, key: str) -> str:
    return _columns_by_key(entity)[key].label() if key else ""


def job_message(job: ImportJob) -> str:
    params = dict(job.error_params)
    if job.error_code == "missing_columns":  # stored as keys, shown as the template names them
        params["columns"] = [column_label(job.entity, key) for key in params["columns"]]
    return render(JOB_MESSAGES, job.error_code, params)


class ImportProblemSerializer(serializers.Serializer[Any]):
    code = serializers.CharField()
    message = serializers.CharField()
    params = serializers.DictField()
    reference = serializers.CharField(
        help_text="For support: the same reference is in the worker log. Often empty."
    )


class ImportWarningSerializer(serializers.Serializer[Any]):
    code = serializers.ChoiceField(choices=sorted(WARNING_MESSAGES))
    message = serializers.CharField()
    params = serializers.DictField()


class ImportPreviewRowSerializer(serializers.Serializer[Any]):
    row = serializers.IntegerField(help_text="As the spreadsheet numbers it: the header is row 1.")
    values = serializers.DictField(help_text="The record as it will be stored.")


class ImportJobSerializer(serializers.ModelSerializer[ImportJob]):
    entity = serializers.ChoiceField(choices=Entity.values)
    status = serializers.ChoiceField(choices=Status.values)
    file_format = serializers.CharField()
    error = serializers.SerializerMethodField()
    warnings = serializers.SerializerMethodField()
    can_commit = serializers.SerializerMethodField(
        help_text="The commit is allowed now: checked with valid rows, or failed and retryable."
    )
    is_stalled = serializers.SerializerMethodField(
        help_text="No sign of life from the worker for too long; the job will be marked failed."
    )

    class Meta:
        model = ImportJob
        fields = [
            "id",
            "entity",
            "file_name",
            "file_format",
            "file_size",
            "status",
            "total_rows",
            "rows_checked",
            "blank_rows",
            "valid_rows",
            "invalid_rows",
            "imported_rows",
            "error",
            "warnings",
            "can_commit",
            "is_stalled",
            "created_at",
            "checked_at",
            "commit_requested_at",
            "finished_at",
            "details_removed_at",
        ]
        read_only_fields = fields

    @extend_schema_field(ImportProblemSerializer(allow_null=True))
    def get_error(self, job: ImportJob) -> dict[str, Any] | None:
        if not job.error_code:
            return None
        return {
            "code": job.error_code,
            "message": job_message(job),
            "params": job.error_params,
            "reference": job.error_reference,
        }

    @extend_schema_field(ImportWarningSerializer(many=True))
    def get_warnings(self, job: ImportJob) -> list[dict[str, Any]]:
        return [
            {**w, "message": render(WARNING_MESSAGES, w["code"], w["params"])} for w in job.warnings
        ]

    def get_can_commit(self, job: ImportJob) -> bool:
        return services.can_commit(job)

    def get_is_stalled(self, job: ImportJob) -> bool:
        return services.is_stalled(job)


class ImportJobDetailSerializer(ImportJobSerializer):
    preview = ImportPreviewRowSerializer(many=True, read_only=True)

    class Meta(ImportJobSerializer.Meta):
        fields = [*ImportJobSerializer.Meta.fields, "preview"]
        read_only_fields = fields


class ImportRowErrorSerializer(serializers.ModelSerializer[ImportRowError]):
    job = serializers.IntegerField(source="job_id")
    column_label = serializers.SerializerMethodField(
        help_text="The column as the template names it; empty when the whole row is refused."
    )
    message = serializers.SerializerMethodField()

    class Meta:
        model = ImportRowError
        fields = [
            "id",
            "job",
            "row",
            "column",
            "column_label",
            "value",
            "code",
            "params",
            "message",
        ]
        read_only_fields = fields

    def get_column_label(self, error: ImportRowError) -> str:
        return column_label(error.job.entity, error.column)

    def get_message(self, error: ImportRowError) -> str:
        return render(ROW_MESSAGES, error.code, error.params)


class ImportColumnSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    required = serializers.BooleanField()  # type: ignore[assignment]
    hint = serializers.CharField()


class ImportTemplateSerializer(serializers.Serializer[Any]):
    entity = serializers.ChoiceField(choices=Entity.values)
    columns = ImportColumnSerializer(many=True)


class ImportOptionsSerializer(serializers.Serializer[Any]):
    max_file_bytes = serializers.IntegerField()
    max_rows = serializers.IntegerField()
    templates = ImportTemplateSerializer(many=True)
