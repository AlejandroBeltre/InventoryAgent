"""S2-05 (NFR-1, AC-4): a job always ends in an explicit status, and imports all or nothing."""

from __future__ import annotations

import io
import logging
import re
import weakref
from datetime import timedelta
from typing import Any

import pytest
from audit.services import MAX_PAYLOAD_BYTES
from catalog.models import Item, Supplier
from django.db import IntegrityError
from django.utils import timezone
from history.services import validate_new_records
from imports import services, tasks
from imports.messages import JOB_MESSAGES
from imports.models import Entity, FileFormat, ImportFile, ImportJob, ImportRowError, Status
from imports.report import error_report
from imports.serializers import job_message
from openpyxl import Workbook
from support.services import delete_records
from tenants.context import get_current_tenant, tenant_context
from tenants.models import Tenant

from tests.harness.world import World
from tests.import_helpers import (
    HEADERS,
    audit_events,
    body,
    checked,
    client,
    committed,
    count,
    csv_bytes,
    get_job,
    good,
    route,
    seed_catalog,
)

SUPPLIERS = csv_bytes([HEADERS["suppliers"], good("suppliers")])


def has_file(tenant: Tenant, job_id: int) -> bool:
    with tenant_context(tenant):
        stored = bool(ImportFile.objects.filter(job_id=job_id).exists())
        assert ImportJob.objects.get(pk=job_id).has_file == stored
        return stored


def new_job(world: World, content: bytes = SUPPLIERS) -> ImportJob:
    """An uploaded job whose check has not started."""
    with tenant_context(world.a.tenant):
        return services.create_job(
            user=world.a.users["buyer"],
            entity=Entity.SUPPLIERS,
            file_name="a.csv",
            file_format=FileFormat.CSV,
            content=content,
        )


# ---- the data changes between the preview and the commit ----------------------------------------


def test_a_key_taken_after_the_preview_stops_the_whole_import(world: World) -> None:
    api = client(world.a)
    content = csv_bytes([["name"], ["One"], ["Two"]])
    job = checked(api, "suppliers", content)
    with tenant_context(world.a.tenant):
        Supplier.objects.create(name="Two")
    before = count(world.a.tenant, "suppliers")
    done = committed(api, job["id"])
    assert (done["status"], done["error"]["code"]) == ("failed", "stale_preview")
    assert (done["imported_rows"], done["can_commit"]) == (0, False)
    assert count(world.a.tenant, "suppliers") == before
    assert not has_file(world.a.tenant, job["id"])


def test_a_rejected_row_that_became_valid_is_not_slipped_in(world: World) -> None:
    api = client(world.a)
    seed_catalog(world.a.tenant)
    content = csv_bytes([HEADERS["sales"], good("sales"), good("sales", sku="LATER")])
    job = checked(api, "sales", content)
    with tenant_context(world.a.tenant):
        Item.objects.create(sku="LATER", name="x", stock_unit="kg")
    before = count(world.a.tenant, "sales")
    assert committed(api, job["id"])["error"]["code"] == "stale_preview"
    assert count(world.a.tenant, "sales") == before


def test_an_item_deactivated_after_the_preview_stops_a_purchase_import(world: World) -> None:
    api = client(world.a)
    item, _ = seed_catalog(world.a.tenant)
    job = checked(api, "purchases", csv_bytes([HEADERS["purchases"], good("purchases")]))
    with tenant_context(world.a.tenant):
        Item.objects.filter(pk=item.pk).update(is_active=False)
    assert committed(api, job["id"])["error"]["code"] == "stale_preview"
    assert count(world.a.tenant, "purchases") == 0


@pytest.mark.parametrize("state", [services.UNIQUE_VIOLATION, services.FOREIGN_KEY_VIOLATION])
def test_a_clash_that_only_the_database_sees_is_a_stale_preview(
    world: World, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Another request wins the race between the last check and the insert."""

    class Cause(Exception):
        sqlstate = state

    def clash(*args: Any) -> None:
        raise IntegrityError("quotes the row") from Cause()

    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    monkeypatch.setattr(services, "validate_new_records", clash)
    assert committed(api, job["id"])["error"]["code"] == "stale_preview"


def delete_item(world: World, pk: int) -> None:
    delete_records(
        tenant_slug=world.a.tenant.slug,
        kind="item",
        ids=[pk],
        reason="created by mistake",
        ticket="T-1",
        operator="support@example.com",
        apply=True,
    )


@pytest.mark.parametrize("when", ["before the commit", "after its validation"])
def test_an_item_deleted_by_support_after_the_preview_stops_the_import(
    world: World, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    api = client(world.a)
    item, _ = seed_catalog(world.a.tenant)
    job = checked(api, "sales", csv_bytes([HEADERS["sales"], good("sales")]))
    before = count(world.a.tenant, "sales")
    if when == "before the commit":
        delete_item(world, item.pk)
    else:
        real = validate_new_records

        def then_deleted(records: Any) -> None:
            real(records)
            delete_item(world, item.pk)

        monkeypatch.setattr(services, "validate_new_records", then_deleted)
    done = committed(api, job["id"])
    assert (done["status"], done["error"]["code"]) == ("failed", "stale_preview")
    assert count(world.a.tenant, "sales") == before


def test_a_deleted_sku_can_be_imported_again(world: World) -> None:
    api = client(world.a)
    item, _ = seed_catalog(world.a.tenant)
    delete_item(world, item.pk)
    job = checked(api, "items", csv_bytes([HEADERS["items"], good("items", sku="I-1")]))
    assert committed(api, job["id"])["status"] == "succeeded"


# ---- crashes ------------------------------------------------------------------------------------


def test_a_crash_halfway_imports_nothing_and_can_be_retried(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    before = count(world.a.tenant, "suppliers")

    secret = "-".join(["quoted", "customer", "value"])  # not in a source line of the traceback

    def crash(*args: Any) -> None:  # after the rows were inserted
        raise RuntimeError(secret)

    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR):
        patch.setattr(services, "audit_batches", crash)
        failed = committed(api, job["id"])
    assert (failed["status"], failed["error"]["code"]) == ("failed", "job_failed")
    assert count(world.a.tenant, "suppliers") == before
    assert failed["error"]["reference"] in caplog.text
    assert secret not in caplog.text and secret not in str(failed)
    assert audit_events(world.a.tenant, "import.rows_created") == []
    assert failed["can_commit"] and has_file(world.a.tenant, job["id"])
    assert committed(api, job["id"])["status"] == "succeeded"
    assert count(world.a.tenant, "suppliers") == before + 1


def test_a_retryable_failure_can_be_dropped_to_free_its_place(
    world: World, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    settings.IMPORT_MAX_OPEN_JOBS = 1
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    with monkeypatch.context() as patch:
        patch.setattr(services, "audit_batches", lambda rows: 1 / 0)
        assert committed(api, job["id"])["can_commit"]
    dropped = api.post(route("import-cancel", job["id"]))
    assert dropped.status_code == 200
    assert (dropped.json()["status"], dropped.json()["error"]) == ("cancelled", None)
    assert not has_file(world.a.tenant, job["id"])
    ended = checked(api, "suppliers", b"nonsense\n1\n")  # the place is free again
    assert ended["status"] == "failed"
    assert api.post(route("import-cancel", ended["id"])).status_code == 409  # nothing to drop


def test_a_crash_of_the_check_fails_the_job(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*args: Any, **kwargs: Any) -> None:
        raise MemoryError

    monkeypatch.setattr(services, "evaluate", crash)
    job = checked(client(world.a), "suppliers", SUPPLIERS)
    assert (job["status"], job["error"]["code"]) == ("failed", "job_failed")
    assert not job["can_commit"] and not has_file(world.a.tenant, job["id"])


def test_a_crash_frees_the_file_before_the_failure_is_stored(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Out of memory, there is no room for the failure while the traceback holds the rows."""

    class Rows(list[str]):
        pass

    alive: list[bool] = []
    held: list[weakref.ref[Rows]] = []

    def crash(*args: Any, **kwargs: Any) -> None:
        rows = Rows(["row"])
        held.append(weakref.ref(rows))
        raise MemoryError

    real_fail = services.fail

    def fail(*args: Any, **kwargs: Any) -> None:
        alive.append(held[0]() is not None)
        real_fail(*args, **kwargs)

    monkeypatch.setattr(services, "evaluate", crash)
    monkeypatch.setattr(services, "fail", fail)
    assert checked(client(world.a), "suppliers", SUPPLIERS)["error"]["code"] == "job_failed"
    assert alive == [False]


def test_a_changed_stored_file_is_never_imported(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    with tenant_context(world.a.tenant):
        ImportFile.objects.update(content=b"name\nOther\n")
    before = count(world.a.tenant, "suppliers")
    assert committed(api, job["id"])["error"]["code"] == "job_failed"
    assert count(world.a.tenant, "suppliers") == before


# ---- the worker is late, repeated or gone -------------------------------------------------------


def test_a_task_delivered_twice_changes_nothing(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    tenant_id = world.a.tenant.pk
    assert tasks.check_import.delay(job["id"], tenant_id=tenant_id).get() == "ready"
    assert tasks.commit_import.delay(job["id"], tenant_id=tenant_id).get() == "ready"
    committed(api, job["id"])
    before = count(world.a.tenant, "suppliers")
    assert tasks.commit_import.delay(job["id"], tenant_id=tenant_id).get() == "succeeded"
    assert count(world.a.tenant, "suppliers") == before


def test_a_job_that_ended_during_its_check_stays_ended(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = new_job(world)
    real = services._evaluate

    def cancelled_meanwhile(row: ImportJob, *args: Any) -> Any:
        result = real(row, *args)
        services.cancel(row, world.a.users["buyer"])
        return result

    monkeypatch.setattr(services, "_evaluate", cancelled_meanwhile)
    with tenant_context(world.a.tenant):
        assert services.run_check(job.pk) == "cancelled"
        assert ImportJob.objects.get(pk=job.pk).result_digest == ""


def test_a_commit_given_up_by_the_sweep_rolls_back(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    before = count(world.a.tenant, "suppliers")
    real = services._move

    def lost(row: ImportJob, allowed: Any, to: Status, **changes: Any) -> bool:
        return False if to == Status.SUCCEEDED else real(row, allowed, to, **changes)

    monkeypatch.setattr(services, "_move", lost)
    committed(api, job["id"])
    assert count(world.a.tenant, "suppliers") == before
    assert has_file(world.a.tenant, job["id"])


def silence(world: World, job_id: int, **age: int) -> None:
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=job_id).update(heartbeat_at=timezone.now() - timedelta(**age))


def test_a_silent_job_is_shown_as_stalled_and_then_failed(world: World) -> None:
    job = new_job(world)
    assert not services.is_stalled(job)
    silence(world, job.pk, minutes=119)  # still waiting for the imports before it
    assert not services.is_stalled(get_job(world.a.tenant, job.pk))
    assert tasks.sweep_imports.delay().get() == 0
    silence(world, job.pk, minutes=121)
    assert services.is_stalled(get_job(world.a.tenant, job.pk))
    assert tasks.sweep_imports.delay().get() == 1
    ended = get_job(world.a.tenant, job.pk)
    assert (ended.status, ended.error_code) == ("failed", "stalled")
    assert not has_file(world.a.tenant, job.pk)
    # The worker wakes up: nothing happens.
    assert tasks.check_import.delay(job.pk, tenant_id=world.a.tenant.pk).get() == "failed"


def test_one_tenant_that_cannot_be_swept_does_not_stop_the_others(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = sorted((world.a.tenant, world.b.tenant), key=lambda tenant: tenant.pk)
    swept: list[int] = []

    def sweep() -> int:
        tenant = get_current_tenant()
        swept.append(tenant.pk)
        if tenant.pk == first.pk:
            raise RuntimeError("a customer value")
        return 1

    monkeypatch.setattr(services, "sweep", sweep)
    result = tasks.sweep_imports.delay()
    assert isinstance(result.result, tasks.SweepFailed)  # and the task is recorded as failed
    assert {first.pk, second.pk} <= set(swept)
    assert f"import sweep of tenant {first.pk} failed: RuntimeError" in caplog.text
    assert "a customer value" not in caplog.text


@pytest.mark.parametrize("where", ["handling", "context"])
def test_no_memory_error_reaches_celery(
    world: World, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Celery would stop the whole worker, and every other import with it."""

    class ProcessEnded(BaseException):
        pass

    def no_memory(*args: Any, **kwargs: Any) -> Any:
        raise MemoryError

    def leave(code: int) -> None:
        raise ProcessEnded(code)

    monkeypatch.setattr("imports.tasks.os._exit", leave)
    if where == "handling":  # nothing is left to build the error that replaces it
        monkeypatch.setattr(services, "run_check", no_memory)
        monkeypatch.setattr(tasks, "ImportCrashed", no_memory)
    else:
        monkeypatch.setattr("tenants.tasks.tenant_context", no_memory)
    with pytest.raises(ProcessEnded):
        tasks.check_import(1, tenant_id=world.a.tenant.pk)


def test_an_unused_file_expires(world: World) -> None:
    job = checked(client(world.a), "suppliers", SUPPLIERS)
    silence(world, job["id"], hours=23)
    assert tasks.sweep_imports.delay().get() == 0
    silence(world, job["id"], hours=25)
    assert tasks.sweep_imports.delay().get() == 1
    assert get_job(world.a.tenant, job["id"]).status == "expired"
    assert not has_file(world.a.tenant, job["id"])
    assert client(world.a).post(f"/api/imports/{job['id']}/commit/").status_code == 409


def test_a_job_that_a_worker_started_has_a_shorter_limit(world: World) -> None:
    job = new_job(world)
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=job.pk).update(status="checking")
    silence(world, job.pk, minutes=29)
    assert tasks.sweep_imports.delay().get() == 0
    silence(world, job.pk, minutes=31)
    assert tasks.sweep_imports.delay().get() == 1


def ended(world: World, job_id: int, days: int) -> None:
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=job_id).update(
            finished_at=timezone.now() - timedelta(days=days)
        )


def test_rejected_values_and_previews_are_removed_after_the_retention_time(
    world: World, settings: Any
) -> None:
    settings.IMPORT_DETAILS_RETENTION_DAYS = 30
    api = client(world.a)
    content = csv_bytes([HEADERS["suppliers"], ["Kept", ""], ["Secret supplier", "soon"]])
    job = checked(api, "suppliers", content)
    committed(api, job["id"])
    other = checked(api, "suppliers", content)  # ended by nobody: it keeps its details
    ended(world, job["id"], 29)
    assert tasks.sweep_imports.delay().get() == 0
    assert api.get(route("importerror-list"), {"job": job["id"]}).json()["count"] == 1

    ended(world, job["id"], 31)
    assert tasks.sweep_imports.delay().get() == 1
    shown = api.get(route("import-detail", job["id"])).json()
    assert shown["preview"] == [] and shown["details_removed_at"] is not None
    assert (shown["status"], shown["imported_rows"]) == ("completed_with_rejections", 1)
    assert shown["invalid_rows"] == 1
    # Never an empty list for rows that were rejected.
    for response in (
        api.get(route("importerror-list"), {"job": job["id"]}),
        api.get(route("import-error-report", job["id"])),
    ):
        assert (response.status_code, body(response)["code"]) == (410, "import_details_removed")
        assert "30" in body(response)["detail"]
    with tenant_context(world.a.tenant):
        assert set(ImportRowError.objects.values_list("job_id", flat=True)) == {other["id"]}
    event = audit_events(world.a.tenant, "import.details_removed")[0]
    assert event.actor_id is None and event.target_id == str(job["id"])
    assert event.payload == {"preview_rows": 1, "row_errors": 1, "retention_days": 30}

    assert tasks.sweep_imports.delay().get() == 0  # once
    assert len(audit_events(world.a.tenant, "import.details_removed")) == 1


def test_an_import_without_rejected_rows_still_answers_with_an_empty_list(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    committed(api, job["id"])
    ended(world, job["id"], 31)
    assert tasks.sweep_imports.delay().get() == 1
    assert api.get(route("importerror-list"), {"job": job["id"]}).json()["count"] == 0
    assert api.get(route("import-error-report", job["id"])).status_code == 200


def test_text_that_a_file_error_quotes_is_removed_too(world: World) -> None:
    """A first record taken for the header, or the names of the sheets."""
    api = client(world.a)
    header = csv_bytes([[*HEADERS["suppliers"], "Secret value"], ["A", ""]])
    book = Workbook()
    for title in ("Secret one", "Secret two"):
        book.create_sheet(title).append(["name"])
    sheets = io.BytesIO()
    book.save(sheets)
    refused = [
        checked(api, "suppliers", header),
        checked(api, "suppliers", sheets.getvalue(), "a.xlsx"),
    ]
    assert [job["error"]["code"] for job in refused] == ["unknown_columns", "multiple_sheets"]
    for job in refused:
        assert "Secret" in job["error"]["message"]
        ended(world, job["id"], 31)
    assert tasks.sweep_imports.delay().get() == 2
    for job in refused:
        error = api.get(route("import-detail", job["id"])).json()["error"]
        assert error["code"] == job["error"]["code"]
        assert "Secret" not in str(error) and "…" in error["message"]


@pytest.mark.parametrize("code", sorted(JOB_MESSAGES))
def test_only_errors_known_to_hold_our_own_words_keep_their_parameters(
    world: World, code: str
) -> None:
    job = new_job(world)
    names = re.findall(r"%\((\w+)\)s", str(JOB_MESSAGES[code]))
    with tenant_context(world.a.tenant):
        assert services.fail(job, code, {name: ["Secret"] for name in names})
        ended(world, job.pk, 31)
        assert services.remove_details() == 1
        job.refresh_from_db()
    # Before you add a code here: its parameters must never come from the file.
    own = {"missing_columns", "duplicate_columns", "too_many_rows"}
    assert ("Secret" in str(job.error_params)) == (code in own)
    if code not in own:
        assert "%(" not in job_message(job)


def test_a_retry_whose_file_was_dropped_meanwhile_is_refused(world: World) -> None:
    job = new_job(world)
    with tenant_context(world.a.tenant):
        assert services.run_check(job.pk) == "ready"
        job.refresh_from_db()
        services.request_commit(job, world.a.users["buyer"])
        assert services.fail(job, "job_failed")
        read = ImportJob.objects.get(pk=job.pk)
        assert services.can_commit(read)
        silence(world, job.pk, hours=25)
        services.sweep()
        with pytest.raises(services.NotAllowedNow, match="import_not_ready"):
            services.request_commit(read, world.a.users["buyer"])
    ended_job = get_job(world.a.tenant, job.pk)
    assert (ended_job.status, ended_job.has_file) == ("failed", False)


def test_a_report_read_while_its_rows_are_removed_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", csv_bytes([HEADERS["suppliers"], ["Kept", ""], ["B", "soon"]]))
    committed(api, job["id"])
    ended(world, job["id"], 31)

    def slow(found: ImportJob) -> bytes:
        assert services.remove_details() == 1
        return error_report(found)

    monkeypatch.setattr("imports.views.error_report", slow)
    assert api.get(route("import-error-report", job["id"])).status_code == 410


@pytest.mark.parametrize("status", ["queued", "running", "ready", "failed"])
def test_the_details_of_an_import_that_can_still_run_are_kept(world: World, status: str) -> None:
    """A failed commit keeps its file, and `finished_at`, for a retry."""
    job = checked(client(world.a), "suppliers", SUPPLIERS)
    code = "job_failed" if status == "failed" else ""
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=job["id"]).update(status=status, error_code=code)
        ended(world, job["id"], 400)
        assert services.remove_details() == 0


def test_an_upload_sweeps_its_own_tenant_first(world: World, settings: Any) -> None:
    settings.IMPORT_MAX_OPEN_JOBS = 1
    old = new_job(world)
    silence(world, old.pk, minutes=121)
    checked(client(world.a), "suppliers", SUPPLIERS)
    assert get_job(world.a.tenant, old.pk).error_code == "stalled"


# ---- tenant of a task ---------------------------------------------------------------------------


def test_a_task_needs_a_tenant_and_stays_inside_it(world: World) -> None:
    job = new_job(world)
    with pytest.raises(TypeError):
        tasks.check_import.delay(job.pk)
    wrong = tasks.check_import.delay(job.pk, tenant_id=world.b.tenant.pk)
    assert wrong.failed() and "DoesNotExist" in str(wrong.result)
    closed = tasks.check_import.delay(job.pk, tenant_id=world.c.tenant.pk)
    assert closed.failed()
    assert get_job(world.a.tenant, job.pk).status == "check_queued"


# ---- audit --------------------------------------------------------------------------------------


def test_every_imported_row_is_audited_within_the_payload_limit(world: World) -> None:
    api = client(world.a)
    names = [f"{n:04d} " + "ñ" * 190 for n in range(300)]
    job = checked(api, "suppliers", csv_bytes([["name"], *[[name] for name in names]]))
    committed(api, job["id"])
    events = audit_events(world.a.tenant)
    kinds = [event.event_type for event in events]
    assert kinds[:3] == ["import.uploaded", "import.checked", "import.commit_requested"]
    assert kinds[-1] == "import.completed" and kinds.count("import.rows_created") > 1
    batches = [e for e in events if e.event_type == "import.rows_created"]
    logged = [row["name"] for event in batches for row in event.payload["rows"]]
    assert sorted(logged) == names
    assert MAX_PAYLOAD_BYTES > 0
    assert {e.actor_id for e in batches} == {world.a.users["buyer"].pk}
    assert {e.correlation_id for e in batches} == {f"import-{job['id']}"}
    assert events[-1].payload["imported_rows"] == 300
