"""S2-05: the bulk import against concurrent changes, with real transactions (PostgreSQL)."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from accounts.models import User
from catalog.models import Item, Supplier
from catalog.services import ensure_default_location
from django.db import DatabaseError, connection, transaction
from history.models import Purchase, Sale
from history.services import get_default_location
from imports import services
from imports.models import Entity, FileFormat, ImportJob
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.import_helpers import HEADERS, csv_bytes, good, seed_catalog
from tests.membership_helpers import member

pytestmark = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs row locks (PostgreSQL)"
)


def ready_job(tenant: Tenant, entity: Entity) -> tuple[ImportJob, Any]:
    user = User.objects.create_user("importer@example.com", "a-long-passphrase-1")
    member(user, tenant, "buyer")
    ensure_default_location(tenant)
    with tenant_context(tenant):
        job = services.create_job(
            user=user,
            entity=entity,
            file_name="a.csv",
            file_format=FileFormat.CSV,
            content=csv_bytes([HEADERS[entity.value], good(entity.value)]),
        )
        assert services.run_check(job.pk) == "ready"
        job.refresh_from_db()
        services.request_commit(job, user)
    return job, user


def paused_commit(
    monkeypatch: pytest.MonkeyPatch, tenant: Tenant, job: ImportJob, after: str
) -> tuple[threading.Thread, threading.Event, threading.Event, list[str]]:
    """Run the commit in a thread that stops after `after` until it is released."""
    reached, release, outcome = threading.Event(), threading.Event(), []
    real = getattr(services, after)

    def stop(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        reached.set()
        release.wait(20)
        return result

    monkeypatch.setattr(services, after, stop)

    def run() -> None:
        try:
            with tenant_context(tenant):
                outcome.append(services.run_commit(job.pk))
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread, reached, release, outcome


def test_a_purchase_import_blocks_a_racing_deactivation_but_not_child_inserts(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    item, supplier = seed_catalog(tenant)
    job, _ = ready_job(tenant, Entity.PURCHASES)
    thread, reached, release, outcome = paused_commit(
        monkeypatch, tenant, job, "validate_new_records"
    )
    try:
        assert reached.wait(20)
        for model, pk in ((Item, item.pk), (Supplier, supplier.pk)):
            with tenant_context(tenant), pytest.raises(DatabaseError), transaction.atomic():
                model.objects.select_for_update(nowait=True, no_key=True, of=("self",)).get(pk=pk)
        with tenant_context(tenant), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '3s'")
            Sale.objects.create(
                item=item, location=get_default_location(), date="2026-01-01", quantity=1
            )
    finally:
        release.set()
        thread.join(30)
    assert outcome == ["succeeded"]
    with tenant_context(tenant):
        assert Purchase.objects.count() == 1


def test_a_key_stored_during_the_commit_fails_the_import_as_stale(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    job, _ = ready_job(tenant, Entity.SUPPLIERS)
    thread, reached, release, outcome = paused_commit(
        monkeypatch, tenant, job, "validate_new_records"
    )
    try:
        assert reached.wait(20)
        with tenant_context(tenant):
            Supplier.objects.create(name="New supplier")
    finally:
        release.set()
        thread.join(30)
    assert outcome == ["failed"]
    with tenant_context(tenant):
        assert ImportJob.objects.get().error_code == "stale_preview"
        assert Supplier.objects.count() == 1


def test_a_job_given_up_during_its_commit_imports_nothing(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    job, _ = ready_job(tenant, Entity.SUPPLIERS)
    thread, reached, release, outcome = paused_commit(
        monkeypatch, tenant, job, "validate_new_records"
    )
    try:
        assert reached.wait(20)
        with tenant_context(tenant):
            assert services.fail(job, "stalled")
    finally:
        release.set()
        thread.join(30)
    assert outcome == ["failed"]
    with tenant_context(tenant):
        assert ImportJob.objects.get().error_code == "stalled"
        assert not Supplier.objects.exists()


def test_parallel_uploads_cannot_pass_the_limit_of_open_imports(
    transactional_audit_db: None, settings: Any
) -> None:
    settings.IMPORT_MAX_OPEN_JOBS = 3
    settings.IMPORT_MAX_WORKING_JOBS = 100
    assert parallel_uploads(8) == ["stored"] * 3 + ["too_many_open_imports"] * 5


def test_parallel_uploads_cannot_pass_the_limits_of_working_imports_and_of_uploads(
    transactional_audit_db: None, settings: Any
) -> None:
    settings.IMPORT_MAX_WORKING_JOBS = 2
    assert parallel_uploads(6) == ["stored"] * 2 + ["too_many_working_imports"] * 4
    settings.IMPORT_MAX_UPLOADS_PER_HOUR = 1
    assert parallel_uploads(6, slug="other") == ["stored"] + ["too_many_uploads"] * 5


def parallel_uploads(threads: int, slug: str = "race") -> list[str]:
    """Upload from many threads at the same moment. How each one ended, sorted."""
    tenant = Tenant.objects.create(name=slug, slug=slug)
    user = User.objects.create_user(f"{slug}@example.com", "a-long-passphrase-1")
    member(user, tenant, "buyer")
    together = threading.Barrier(threads)
    outcome: list[str] = []

    def run() -> None:
        try:
            with tenant_context(tenant):
                together.wait(20)
                services.create_job(
                    user=user,
                    entity=Entity.SUPPLIERS,
                    file_name="a.csv",
                    file_format=FileFormat.CSV,
                    content=b"x" * 200_000,
                )
            outcome.append("stored")
        except services.NotAllowedNow as exc:
            outcome.append(exc.code)
        except services.TooManyUploads:
            outcome.append("too_many_uploads")
        finally:
            connection.close()

    workers = [threading.Thread(target=run) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    with tenant_context(tenant):
        assert ImportJob.objects.count() == outcome.count("stored")
    return sorted(outcome)


def test_a_commit_request_waits_for_the_uploads_of_its_tenant_only(
    transactional_audit_db: None,
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    job, user = ready_job(tenant, Entity.SUPPLIERS)
    with tenant_context(tenant):
        ImportJob.objects.filter(pk=job.pk).update(status="ready")
        job.refresh_from_db()
    outcome: list[str] = []

    def request() -> None:
        try:
            with tenant_context(tenant), transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '500ms'")
                services.request_commit(job, user)
            outcome.append("queued")
        except DatabaseError:
            outcome.append("waited")
        finally:
            connection.close()

    def attempt() -> None:
        thread = threading.Thread(target=request)
        thread.start()
        thread.join(20)

    other = Tenant.objects.create(name="Other", slug="other")
    with transaction.atomic(), tenant_context(tenant):
        services._lock_tenant()
        attempt()
    with transaction.atomic(), tenant_context(other):
        services._lock_tenant()
        attempt()
    assert outcome == ["waited", "queued"]
