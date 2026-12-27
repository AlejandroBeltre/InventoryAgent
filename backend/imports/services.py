"""The life of an import job: upload, check, commit, cancel, expiry. The only writer of its tables.

Rules:
* Every change of status is conditional on the status before it, so a task that Celery delivers
  twice, or that wakes up after its job was cancelled or given up, changes nothing.
* The commit is ONE transaction: every valid row and its audit events, or none (AC-4). At its end
  it locks the job and requires it to be running still.
* The commit evaluates the same bytes again. If the outcome is not exactly the one that was
  previewed, it fails with `stale_preview` and imports nothing.
"""

from __future__ import annotations

import hashlib
import logging
import math
import traceback
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

from audit.context import correlation_scope
from audit.services import MAX_PAYLOAD_BYTES, record_event, snapshot
from catalog.services import InactiveReference
from catalog.views import AUDIT_EXCLUDE
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.utils import timezone
from history.services import validate_new_records
from tenants.context import get_current_tenant
from tenants.exceptions import TenantMismatch
from tenants.models import Tenant, TenantOwnedModel

from . import storage
from .evaluate import MODELS, Evaluation, evaluate
from .models import (
    CANCELLABLE,
    WAITING,
    WORKING,
    Entity,
    FileFormat,
    ImportJob,
    ImportRowError,
    Status,
)
from .readers import FileProblem

logger = logging.getLogger(__name__)

BATCH = 1000
# The job errors whose parameters are our own words and numbers. Those of any other error may quote
# the file, so `remove_details` clears them.
OWN_PARAMS = ("missing_columns", "duplicate_columns", "too_many_rows")
UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"


class NotAllowedNow(Exception):
    """The job's status does not allow the request. `code` is the API error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TooManyUploads(Exception):
    """The tenant used up its uploads. `retry_after` is in seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(retry_after)
        self.retry_after = retry_after


class StalePreview(Exception):
    """The data changed since the check, so the outcome would not be the previewed one."""


class JobGone(Exception):
    """The job was cancelled or given up while this worker was on it."""


def _event(job: ImportJob, verb: str, actor: AbstractBaseUser | None, **payload: Any) -> None:
    with correlation_scope(f"import-{job.pk}"):
        record_event(event_type=f"import.{verb}", actor=actor, target=job, payload=payload)


def _move(
    job: ImportJob,
    allowed: tuple[Status, ...],
    to: Status,
    *,
    needs_file: bool = False,
    **changes: Any,
) -> bool:
    """Change the status if it is one of `allowed`. False when it is not (any more)."""
    now = timezone.now()
    jobs = ImportJob.objects.filter(pk=job.pk, status__in=allowed)
    if needs_file:
        jobs = jobs.filter(has_file=True)
    return bool(jobs.update(status=to, heartbeat_at=now, **changes))


# ---- upload -------------------------------------------------------------------------------------


def _lock_tenant() -> None:
    """Uploads and commit requests of one tenant take turns, so that a count they check cannot
    change before they are done. Inserts never wait for this lock (accounts/locking.py)."""
    Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)


def _check_upload_rate(now: datetime) -> None:
    """At most IMPORT_MAX_UPLOADS_PER_HOUR in any hour. Jobs are never deleted, so they count it."""
    hour = timedelta(hours=1)
    limit = settings.IMPORT_MAX_UPLOADS_PER_HOUR
    latest = ImportJob.objects.filter(created_at__gt=now - hour).order_by("-created_at")
    times = list(latest.values_list("created_at", flat=True)[:limit])
    if len(times) >= limit:
        # The oldest of the last `limit` uploads has to be an hour old.
        raise TooManyUploads(max(1, math.ceil((times[-1] + hour - now).total_seconds())))


def _check_working() -> None:
    if ImportJob.objects.filter(status__in=WORKING).count() >= settings.IMPORT_MAX_WORKING_JOBS:
        raise NotAllowedNow("too_many_working_imports")


def create_job(
    *, user: Any, entity: Entity, file_name: str, file_format: FileFormat, content: bytes
) -> ImportJob:
    """Store the file and the job, `check_queued`. The caller starts the check afterwards."""
    sweep()
    digest = hashlib.sha256(content).hexdigest()
    with transaction.atomic():
        _lock_tenant()
        now = timezone.now()
        _check_upload_rate(now)
        if ImportJob.objects.filter(has_file=True).count() >= settings.IMPORT_MAX_OPEN_JOBS:
            raise NotAllowedNow("too_many_open_imports")
        _check_working()
        job: ImportJob = ImportJob.objects.create(
            entity=entity,
            file_name=file_name,
            file_format=file_format,
            file_size=len(content),
            file_sha256=digest,
            created_by=user,
            created_at=now,
            heartbeat_at=now,
        )
        storage.save(job, content)
        _event(
            job,
            "uploaded",
            user,
            entity=entity.value,
            file_name=file_name,
            file_size=len(content),
            file_sha256=digest,
        )
    return job


# ---- check --------------------------------------------------------------------------------------


def run_check(job_id: int) -> str:
    """Worker: evaluate the file and store the preview and the errors. Returns the status."""
    job: ImportJob = ImportJob.objects.get(pk=job_id)
    if not _move(job, (Status.CHECK_QUEUED,), Status.CHECKING):
        return _status(job)
    try:
        return _check(job)
    except JobGone:
        return _status(job)
    except FileProblem as problem:
        fail(job, problem.code, problem.params)
        return _status(job)
    except Exception as exc:
        _crash(job, exc)
        raise


def _check(job: ImportJob) -> str:
    def progress(done: int, total: int) -> None:
        if not _move(job, (Status.CHECKING,), Status.CHECKING, rows_checked=done, total_rows=total):
            raise JobGone

    result = _evaluate(job, progress)
    warnings = [*_same_file_warning(job), *result.warnings]
    errors = [
        ImportRowError(
            job=job,
            row=error.row,
            column=error.column,
            value=error.value,
            code=error.code,
            params=error.params,
        )
        for error in result.errors
    ]
    with transaction.atomic():
        ImportRowError.objects.bulk_create(errors, batch_size=BATCH)
        moved = _move(
            job,
            (Status.CHECKING,),
            Status.READY,
            blank_rows=result.blank_rows,
            valid_rows=len(result.records),
            invalid_rows=result.invalid_rows,
            preview=[
                {"row": number, "values": preview_values(record)}
                for number, record in result.records[: settings.IMPORT_PREVIEW_ROWS]
            ],
            warnings=warnings,
            result_digest=result.digest,
            checked_at=timezone.now(),
        )
        if not moved:
            raise JobGone
        _event(
            job,
            "checked",
            None,
            total_rows=result.total_rows,
            valid_rows=len(result.records),
            invalid_rows=result.invalid_rows,
        )
    return Status.READY.value


def _evaluate(job: ImportJob, progress: Any = lambda done, total: None) -> Evaluation:
    content = storage.load(job)
    if hashlib.sha256(content).hexdigest() != job.file_sha256:
        raise RuntimeError("the stored import file is not the uploaded one")
    return evaluate(
        Entity(job.entity),
        content,
        job.file_format,
        max_rows=settings.IMPORT_MAX_ROWS,
        on_progress=progress,
    )


def _same_file_warning(job: ImportJob) -> list[dict[str, Any]]:
    earlier = (
        ImportJob.objects.filter(
            entity=job.entity, file_sha256=job.file_sha256, imported_rows__gt=0
        )
        .order_by("-id")
        .first()
    )
    if earlier is None:
        return []
    return [{"code": "same_file_imported", "params": {"import_id": earlier.pk}}]


def preview_values(record: Any) -> dict[str, Any]:
    """The fields of a record as they will be stored, with names in place of ids."""
    values = snapshot(record, (*AUDIT_EXCLUDE, "id", "location"))
    if values.pop("item_id", None) is not None:
        values["sku"] = record.item.sku
        values["item_name"] = record.item.name
        values["stock_unit"] = record.item.stock_unit
    if values.pop("supplier_id", None) is not None:
        values["supplier"] = record.supplier.name
    if "supplier_part_id" in values:
        values["has_supplier_part"] = values.pop("supplier_part_id") is not None
    return values


# ---- commit -------------------------------------------------------------------------------------


def can_commit(job: ImportJob) -> bool:
    """After a check with valid rows. Also after a commit that failed for a technical reason: the
    file is kept for a retry. A stale preview needs a new upload."""
    retry = job.status == Status.FAILED and job.error_code != "stale_preview"
    return bool(
        job.has_file
        and job.valid_rows
        and job.result_digest
        and (job.status == Status.READY or retry)
    )


def request_commit(job: ImportJob, user: Any) -> None:
    """ready (or a retryable failure) -> queued. The caller starts the commit afterwards."""
    sweep()  # an import that lost its worker must not hold a place
    with transaction.atomic():
        _lock_tenant()
        job.refresh_from_db()
        if not can_commit(job):
            ready = job.status == Status.READY
            raise NotAllowedNow("no_valid_rows" if ready else "import_not_ready")
        _check_working()
        moved = _move(
            job,
            (Status(job.status),),
            Status.QUEUED,
            needs_file=True,  # the sweep may drop it at any moment
            committed_by=user,
            commit_requested_at=timezone.now(),
            finished_at=None,
            error_code="",
            error_params={},
            error_reference="",
        )
        if not moved:
            raise NotAllowedNow("import_not_ready")
        _event(job, "commit_requested", user, valid_rows=job.valid_rows)


def run_commit(job_id: int) -> str:
    """Worker: import the valid rows, all or none. Returns the status."""
    job: ImportJob = ImportJob.objects.select_related("committed_by").get(pk=job_id)
    if not _move(job, (Status.QUEUED,), Status.RUNNING):
        return _status(job)
    try:
        with transaction.atomic():
            return _commit(job)
    except JobGone:
        return _status(job)
    except (StalePreview, FileProblem, InactiveReference, TenantMismatch):
        # TenantMismatch: a record that a row names was deleted since `_evaluate` found it.
        fail(job, "stale_preview")
        return _status(job)
    except IntegrityError as exc:
        if _constraint_state(exc) in (UNIQUE_VIOLATION, FOREIGN_KEY_VIOLATION):
            # Someone stored the same key, or removed a referenced record, in between.
            fail(job, "stale_preview")
            return _status(job)
        _crash(job, exc)
        raise
    except Exception as exc:
        _crash(job, exc)
        raise


def _commit(job: ImportJob) -> str:
    result = _evaluate(job)
    if result.digest != job.result_digest:
        raise StalePreview
    records = [record for _, record in result.records]
    validate_new_records(records)
    created = MODELS[Entity(job.entity)].objects.bulk_create(records, batch_size=BATCH)
    status = Status.COMPLETED_WITH_REJECTIONS if result.invalid_rows else Status.SUCCEEDED
    for rows in audit_batches(created):
        _event(job, "rows_created", job.committed_by, entity=job.entity, rows=rows)
    storage.delete(job)
    # Last, so that the lock on the job is short: cancelling and giving up wait for it.
    if not _move(
        job,
        (Status.RUNNING,),
        status,
        imported_rows=len(created),
        has_file=False,
        finished_at=timezone.now(),
    ):
        raise JobGone
    _event(
        job,
        "completed",
        job.committed_by,
        imported_rows=len(created),
        rejected_rows=result.invalid_rows,
        file_sha256=job.file_sha256,
    )
    return status.value


def audit_batches(records: list[TenantOwnedModel]) -> Iterator[list[dict[str, Any]]]:
    """Every created row with its values, in as few audit events as their size limit allows."""
    encoder = DjangoJSONEncoder()
    limit = MAX_PAYLOAD_BYTES - 512  # room for the rest of the payload
    batch: list[dict[str, Any]] = []
    size = 0
    for record in records:
        row = snapshot(record, AUDIT_EXCLUDE)
        row_size = len(encoder.encode(row)) + 2
        if batch and size + row_size > limit:
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += row_size
    if batch:
        yield batch


def _constraint_state(exc: IntegrityError) -> str:
    """The SQLSTATE of a constraint error. SQLite has none: its unique message is mapped."""
    cause = exc.__cause__
    state = getattr(cause, "sqlstate", None)
    if state:
        return str(state)
    return UNIQUE_VIOLATION if "UNIQUE constraint" in str(cause) else ""


# ---- the other endings --------------------------------------------------------------------------


def cancel(job: ImportJob, user: Any) -> None:
    """Drop a job that was not committed, or a failed one whose file waits for a retry: it counts
    as open, so there must be a way to let it go."""
    allowed = (*CANCELLABLE, Status.FAILED) if can_commit(job) else CANCELLABLE
    with transaction.atomic():
        if not _move(
            job,
            allowed,
            Status.CANCELLED,
            has_file=False,
            finished_at=timezone.now(),
            error_code="",
            error_params={},
            error_reference="",
        ):
            raise NotAllowedNow("import_not_cancellable")
        storage.delete(job)
        _event(job, "cancelled", user)


def fail(
    job: ImportJob, code: str, params: dict[str, Any] | None = None, reference: str = ""
) -> bool:
    """Any working status -> failed. False when the job had already ended."""
    current: ImportJob = ImportJob.objects.get(pk=job.pk)
    # A checked file is kept after a technical failure, for a retry.
    keep = bool(current.result_digest) and code != "stale_preview"
    with transaction.atomic():
        if not _move(
            job,
            WORKING,
            Status.FAILED,
            error_code=code,
            error_params=params or {},
            error_reference=reference,
            has_file=keep,
            finished_at=timezone.now(),
        ):
            return False
        if not keep:
            storage.delete(job)
        _event(job, "failed", None, error_code=code, error_reference=reference)
    return True


def _crash(job: ImportJob, exc: Exception) -> None:
    """An unexpected error. The log gets the type and the place, never the message: a database
    error quotes the row. The reference in the job finds the log entry."""
    # First, because the traceback keeps the whole file in memory: after a MemoryError, that can
    # leave no room to log or store the failure.
    traceback.clear_frames(exc.__traceback__)
    reference = uuid.uuid4().hex[:12]
    logger.error(
        "import job %s failed, reference %s: %s\n%s",
        job.pk,
        reference,
        type(exc).__name__,
        "".join(traceback.format_tb(exc.__traceback__)),
    )
    fail(job, "job_failed", reference=reference)


def sweep() -> int:
    """For the current tenant: fail jobs whose worker went silent, and drop files nobody used.

    Runs before every upload and from the scheduled task. Returns how many jobs it changed.
    """
    now = timezone.now()
    changed = 0
    for job in ImportJob.objects.filter(status__in=WORKING):
        if is_stalled(job):
            changed += fail(job, "stalled")
    unused = now - timedelta(hours=settings.IMPORT_FILE_RETENTION_HOURS)
    waiting = (Status.READY, Status.FAILED)
    for job in ImportJob.objects.filter(status__in=waiting, has_file=True, heartbeat_at__lt=unused):
        was = Status(job.status)
        with transaction.atomic():
            if was == Status.READY:
                moved = _move(job, (was,), Status.EXPIRED, has_file=False, finished_at=now)
            else:
                moved = _move(job, (was,), was, has_file=False)
            if moved:
                storage.delete(job)
                _event(job, "file_expired", None)
                changed += 1
    return changed


def is_stalled(job: ImportJob) -> bool:
    waiting = job.status in WAITING
    minutes = settings.IMPORT_WAITING_MINUTES if waiting else settings.IMPORT_STALLED_MINUTES
    silent = timezone.now() - job.heartbeat_at > timedelta(minutes=minutes)
    return job.status in WORKING and silent


def remove_details() -> int:
    """For the current tenant: remove the preview and the rejected values of the imports that ended
    IMPORT_DETAILS_RETENTION_DAYS ago. The job, its counts and its file name stay, and the audit
    log records what was removed. Returns how many jobs it changed. The scheduled task runs it."""
    now = timezone.now()
    old = now - timedelta(days=settings.IMPORT_DETAILS_RETENTION_DAYS)
    ended = ImportJob.objects.filter(
        finished_at__lt=old, details_removed_at__isnull=True, has_file=False
    ).exclude(status__in=WORKING)
    changed = 0
    for job in ended.order_by("pk"):
        changes: dict[str, Any] = {"preview": [], "details_removed_at": now}
        if job.error_code not in OWN_PARAMS:
            changes["error_params"] = {
                key: ["…"] if isinstance(value, list) else "…"
                for key, value in job.error_params.items()
            }
        with transaction.atomic():
            if ended.filter(pk=job.pk).update(**changes):
                removed, _ = ImportRowError.objects.filter(job=job).delete()
                _event(
                    job,
                    "details_removed",
                    None,
                    preview_rows=len(job.preview),
                    row_errors=removed,
                    retention_days=settings.IMPORT_DETAILS_RETENTION_DAYS,
                )
                changed += 1
    return changed


def _status(job: ImportJob) -> str:
    return str(ImportJob.objects.values_list("status", flat=True).get(pk=job.pk))
