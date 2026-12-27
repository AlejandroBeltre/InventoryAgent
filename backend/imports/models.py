"""Import jobs (FR-B3, NFR-1): one uploaded CSV or XLSX file, its check, and its commit.

The life of a job, always in an explicit status:

    check_queued -> checking -> ready -> queued -> running -> succeeded
                                                           -> completed_with_rejections
    Any working status can end in `failed` (with `error_code`), a job that was not committed in
    `cancelled` or, when its file is dropped after the retention time, in `expired`.

`failed` always means that no row was imported: the commit is one transaction.

The uploaded bytes live in `ImportFile`, a separate table so that listing jobs never loads them.
They are in the database because the API writes them and the worker, another service, reads them.
They are deleted when the job ends, or after the retention time.

The preview and the rejected values are customer data too. They are removed some time after the job
ended (`services.remove_details`); the job itself, with its counts, stays.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from tenants.models import TenantOwnedModel


class Entity(models.TextChoices):
    ITEMS = "items", "items"
    SUPPLIERS = "suppliers", "suppliers"
    SUPPLIER_PARTS = "supplier_parts", "supplier_parts"
    SALES = "sales", "sales"
    PURCHASES = "purchases", "purchases"
    STOCK = "stock", "stock"


class FileFormat(models.TextChoices):
    CSV = "csv", "csv"
    XLSX = "xlsx", "xlsx"


class Status(models.TextChoices):
    CHECK_QUEUED = "check_queued", "check_queued"
    CHECKING = "checking", "checking"
    READY = "ready", "ready"
    QUEUED = "queued", "queued"
    RUNNING = "running", "running"
    SUCCEEDED = "succeeded", "succeeded"
    COMPLETED_WITH_REJECTIONS = "completed_with_rejections", "completed_with_rejections"
    FAILED = "failed", "failed"
    CANCELLED = "cancelled", "cancelled"
    EXPIRED = "expired", "expired"


# A worker should be acting on these, so silence for too long means it died.
WORKING = (Status.CHECK_QUEUED, Status.CHECKING, Status.QUEUED, Status.RUNNING)
WAITING = (Status.CHECK_QUEUED, Status.QUEUED)  # no worker has started them yet
CANCELLABLE = (Status.CHECK_QUEUED, Status.CHECKING, Status.READY)


class ImportJob(TenantOwnedModel):
    entity = models.CharField(max_length=20, choices=Entity.choices)
    file_name = models.CharField(max_length=255)
    file_format = models.CharField(max_length=4, choices=FileFormat.choices)
    file_size = models.PositiveIntegerField()
    file_sha256 = models.CharField(max_length=64)
    # False once the uploaded bytes are gone; such a job can no longer be committed.
    has_file = models.BooleanField(default=True)

    status = models.CharField(max_length=30, choices=Status.choices, default=Status.CHECK_QUEUED)
    total_rows = models.PositiveIntegerField(null=True)  # null until the file has been read
    rows_checked = models.PositiveIntegerField(default=0)
    blank_rows = models.PositiveIntegerField(default=0)
    valid_rows = models.PositiveIntegerField(null=True)
    invalid_rows = models.PositiveIntegerField(null=True)
    imported_rows = models.PositiveIntegerField(default=0)
    preview = models.JSONField(default=list)  # the first valid rows, as they will be stored
    warnings = models.JSONField(default=list)  # [{code, params}]; rows that import anyway
    # What the check approved. The commit evaluates the file again and must get the same result.
    result_digest = models.CharField(max_length=64, blank=True)

    error_code = models.CharField(max_length=40, blank=True)
    error_params = models.JSONField(default=dict)
    error_reference = models.CharField(max_length=32, blank=True)  # also in the worker log

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    committed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField()
    checked_at = models.DateTimeField(null=True)
    commit_requested_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    heartbeat_at = models.DateTimeField()  # the last sign of progress
    # When the preview and the rejected values were removed (IMPORT_DETAILS_RETENTION_DAYS).
    details_removed_at = models.DateTimeField(null=True)

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(entity__in=Entity.values), name="importjob_entity_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(file_format__in=FileFormat.values),
                name="importjob_format_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=Status.values), name="importjob_status_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(status=Status.FAILED) ^ models.Q(error_code=""),
                name="importjob_failed_has_code",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "-created_at"], name="importjob_recent_idx")]
        ordering = ["-id"]

    @property
    def errors_removed(self) -> bool:
        """There were rejected rows, and their reasons are gone: an empty list would be a lie."""
        return self.details_removed_at is not None and bool(self.invalid_rows)

    def __str__(self) -> str:
        return f"{self.entity} import {self.pk}"


class ImportFile(TenantOwnedModel):
    job = models.ForeignKey(ImportJob, on_delete=models.CASCADE, related_name="files")
    content = models.BinaryField()

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "job"], name="uniq_importfile_tenant_job")
        ]

    def __str__(self) -> str:
        return f"file of import {self.job_id}"


class ImportRowError(TenantOwnedModel):
    """One reason why one row was rejected. A row can have several."""

    job = models.ForeignKey(ImportJob, on_delete=models.CASCADE, related_name="row_errors")
    row = models.PositiveIntegerField()  # as the spreadsheet numbers it: the header is row 1
    column = models.CharField(max_length=40, blank=True)  # a column key; "" for the whole row
    value = models.TextField(blank=True)  # as found in the file, shortened when very long
    code = models.CharField(max_length=40)
    params = models.JSONField(default=dict)

    class Meta(TenantOwnedModel.Meta):
        indexes = [models.Index(fields=["tenant", "job", "row"], name="importrowerror_row_idx")]
        ordering = ["id"]

    def __str__(self) -> str:
        return f"import {self.job_id} row {self.row}: {self.code}"
