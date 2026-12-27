"""S2-05: the import endpoints. Upload rules, roles, tenants, and the actions on a job.

Reads across tenants are in the production registry (tests/harness/endpoints.py)."""

from __future__ import annotations

import io
from datetime import timedelta
from typing import Any

import pytest
from django.test import RequestFactory
from django.utils import timezone
from imports import services, tasks
from imports.models import Entity, FileFormat, ImportFile, ImportJob
from imports.parsers import ImportFileParser, ImportUploadBroken
from kombu.exceptions import OperationalError
from rest_framework.request import Request
from tenants.api import TenantContextMixin
from tenants.context import tenant_context

from tests.harness.routes import enumerate_routes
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
    errors,
    get_job,
    good,
    route,
    seed_catalog,
    upload,
    xlsx_bytes,
)

SUPPLIERS = csv_bytes([HEADERS["suppliers"], good("suppliers")])
MIXED = csv_bytes([HEADERS["suppliers"], good("suppliers"), ["", "maybe"]])


def jobs(world: World) -> int:
    with tenant_context(world.a.tenant):
        return int(ImportJob.objects.count())


# ---- upload -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "name", "code"),
    [
        (b"", "a.csv", "empty_file"),
        (SUPPLIERS, "a.txt", "wrong_type"),
        (SUPPLIERS, "a.xls", "wrong_type"),
        (SUPPLIERS, "a.xlsx", "wrong_type"),
        (xlsx_bytes([["name"]]), "a.csv", "wrong_type"),
        (SUPPLIERS, "", "invalid_file_name"),
        (SUPPLIERS, "../a.csv", "invalid_file_name"),
        (SUPPLIERS, "a\r\nX: y.csv", "invalid_file_name"),
        (SUPPLIERS, "x" * 256 + ".csv", "invalid_file_name"),
    ],
)
def test_refused_uploads_create_no_job(world: World, content: bytes, name: str, code: str) -> None:
    response = upload(client(world.a), "suppliers", content, name)
    assert (response.status_code, body(response)["code"]) == (400, code)
    assert jobs(world) == 0 and audit_events(world.a.tenant) == []


def test_an_unknown_entity_or_parameter_is_refused(world: World) -> None:
    api = client(world.a)
    assert body(upload(api, "locations", SUPPLIERS))["code"] == "invalid_parameter"
    assert body(upload(api, "suppliers&x=1", SUPPLIERS))["code"] == "unknown_parameter"
    assert jobs(world) == 0


def test_a_file_over_the_limit_is_a_413(world: World, settings: Any) -> None:
    settings.IMPORT_MAX_FILE_BYTES = len(SUPPLIERS)
    assert upload(client(world.a), "suppliers", SUPPLIERS).status_code == 201
    response = upload(client(world.a), "suppliers", SUPPLIERS + b"\n")
    assert (response.status_code, body(response)["code"]) == (413, "file_too_large")
    assert jobs(world) == 1


def test_a_cut_upload_is_refused() -> None:
    """A CSV cut at a line end would still parse, with fewer rows. The test client cannot send
    less than it declares, so this calls the parser."""

    class Declared:
        META = {"CONTENT_LENGTH": str(len(SUPPLIERS) + 5)}

    class Broken(io.BytesIO):
        def read(self, *args: Any) -> bytes:
            raise OSError("connection reset")

    context = {"request": Declared()}
    for stream in (io.BytesIO(SUPPLIERS), Broken()):
        with pytest.raises(ImportUploadBroken) as caught:
            ImportFileParser().parse(stream, None, context)
        assert (caught.value.status_code, caught.value.get_codes()) == (400, "upload_failed")


@pytest.mark.parametrize("content_type", ["application/json", "multipart/form-data", "text/csv"])
def test_only_the_raw_file_type_is_accepted(world: World, content_type: str) -> None:
    response = client(world.a).generic(
        "POST",
        route("import-list") + "?entity=suppliers",
        SUPPLIERS.decode(),
        content_type=content_type,
        HTTP_X_FILE_NAME="a.csv",
    )
    assert response.status_code == 415
    assert jobs(world) == 0


def test_the_file_name_keeps_its_letters(world: World) -> None:
    assert checked(client(world.a), "suppliers", SUPPLIERS, "año 1.csv")["file_name"] == "año 1.csv"


def test_open_imports_are_limited(world: World, settings: Any) -> None:
    settings.IMPORT_MAX_OPEN_JOBS = 1
    api = client(world.a)
    first = checked(api, "suppliers", SUPPLIERS)
    response = upload(api, "suppliers", SUPPLIERS)
    assert (response.status_code, body(response)["code"]) == (409, "too_many_open_imports")
    assert api.post(route("import-cancel", first["id"])).status_code == 200
    checked(api, "suppliers", SUPPLIERS)


def test_imports_in_progress_are_limited(world: World, settings: Any) -> None:
    settings.IMPORT_MAX_WORKING_JOBS = 2
    api = client(world.a)
    ready = checked(api, "suppliers", SUPPLIERS)
    with tenant_context(world.a.tenant):
        first, last = (
            services.create_job(  # stored; no worker has seen them
                user=world.a.users["buyer"],
                entity=Entity.SUPPLIERS,
                file_name="a.csv",
                file_format=FileFormat.CSV,
                content=SUPPLIERS,
            )
            for _ in range(2)
        )
        ImportJob.objects.filter(pk=first.pk).update(status="running")
    for response in (
        upload(api, "suppliers", SUPPLIERS),
        api.post(route("import-commit", ready["id"])),
    ):
        assert (response.status_code, body(response)["code"]) == (409, "too_many_working_imports")
    assert checked(client(world.b), "suppliers", SUPPLIERS)["status"] == "ready"
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=last.pk).update(status="succeeded")
    assert committed(api, ready["id"])["status"] == "succeeded"


def test_uploads_per_hour_are_limited_for_each_tenant(world: World, settings: Any) -> None:
    settings.IMPORT_MAX_UPLOADS_PER_HOUR = 2
    api = client(world.a)
    ids = [checked(api, "suppliers", SUPPLIERS)["id"] for _ in range(2)]
    for job_id in ids:  # a cancelled upload counts too
        assert api.post(route("import-cancel", job_id)).status_code == 200
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=ids[0]).update(
            created_at=timezone.now() - timedelta(minutes=50)
        )
    response = upload(api, "suppliers", SUPPLIERS, HTTP_ACCEPT_LANGUAGE="es")
    refused = body(response)
    assert (response.status_code, refused["code"]) == (429, "too_many_uploads")
    assert 0 < refused["retry_after"] <= 600
    assert response["Retry-After"] == str(refused["retry_after"])
    assert "2 archivos en una hora" in refused["detail"] and "10 min" in refused["detail"]
    assert jobs(world) == 2
    assert upload(client(world.b), "suppliers", SUPPLIERS).status_code == 201
    with tenant_context(world.a.tenant):
        ImportJob.objects.filter(pk=ids[0]).update(
            created_at=timezone.now() - timedelta(minutes=61)
        )
    assert upload(api, "suppliers", SUPPLIERS).status_code == 201


def test_the_same_file_twice_is_a_warning_once_it_was_imported(world: World) -> None:
    api = client(world.a)
    seed_catalog(world.a.tenant)
    content = csv_bytes([HEADERS["sales"], good("sales")])
    first = checked(api, "sales", content)
    committed(api, first["id"])
    again = checked(api, "sales", content)
    assert [w["code"] for w in again["warnings"]] == ["same_file_imported"]
    assert again["warnings"][0]["params"] == {"import_id": first["id"]}


# ---- roles and tenants --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "allowed"), [("admin", True), ("buyer", True), ("approver", False), ("viewer", False)]
)
def test_only_editors_import(world: World, role: str, allowed: bool) -> None:
    job = checked(client(world.a), "suppliers", MIXED)
    api = client(world.a, role)
    assert upload(api, "suppliers", SUPPLIERS).status_code == (201 if allowed else 403)
    for action in ("commit", "cancel"):
        mine = checked(client(world.a), "suppliers", SUPPLIERS)
        expected = {"commit": 202, "cancel": 200}[action] if allowed else 403
        assert api.post(route(f"import-{action}", mine["id"])).status_code == expected
        client(world.a).post(route("import-cancel", mine["id"]))
        with tenant_context(world.a.tenant):
            from catalog.models import Supplier

            Supplier.objects.filter(name="New supplier").update(name=f"{role} {action}")
    for path in (
        route("import-list"),
        route("import-detail", job["id"]),
        route("import-error-report", job["id"]),
        route("importerror-list"),
        route("import-list") + "options/",
        route("import-list") + "templates/items/",
    ):
        assert api.get(path).status_code == 200, path


def test_every_import_route_needs_a_role_permission() -> None:
    """Reads need VIEW, writes EDIT_DATA; the read-only routes have no other method."""
    seen = {}
    for found in enumerate_routes("config.urls"):
        if found.name is None or not found.name.startswith("imports:"):
            continue
        view_class: Any = getattr(found.callback, "cls", None)
        assert issubclass(view_class, TenantContextMixin), found.name
        assert [p.__name__ for p in view_class.permission_classes] == ["Can_view"], found.name
        actions = getattr(found.callback, "actions", None)
        methods = (
            set(actions) if actions else {m for m in ("get", "post") if hasattr(view_class, m)}
        )
        seen[found.name.removeprefix("imports:")] = methods - {"head"}
        for method in methods - {"get", "head"}:
            view = view_class()
            view.request = Request(RequestFactory().generic(method.upper(), "/"))
            assert [type(p).__name__ for p in view.get_permissions()] == ["Can_edit_data"]
    assert seen == {
        "options": {"get"},
        "template": {"get"},
        "import-list": {"get", "post"},
        "import-detail": {"get"},
        "import-commit": {"post"},
        "import-cancel": {"post"},
        "import-error-report": {"get"},
        "importerror-list": {"get"},
    }


def test_someone_without_a_membership_reads_nothing(world: World) -> None:
    api = World.client_for(world.no_membership)
    for path in ("options/", "templates/items/", ""):
        assert api.get(route("import-list") + path).status_code == 403
    assert upload(api, "suppliers", SUPPLIERS).status_code == 403


@pytest.mark.parametrize("action", ["commit", "cancel"])
def test_another_tenants_job_answers_like_a_missing_one(world: World, action: str) -> None:
    job = checked(client(world.b), "suppliers", SUPPLIERS)
    api = client(world.a)
    foreign = api.post(route(f"import-{action}", job["id"]))
    missing = api.post(route(f"import-{action}", 999_999))
    assert foreign.status_code == missing.status_code == 404
    assert foreign.content == missing.content
    assert get_job(world.b.tenant, job["id"]).status == "ready"
    assert audit_events(world.a.tenant) == []


def test_rows_land_in_the_callers_tenant(world: World) -> None:
    before = count(world.b.tenant, "suppliers")
    api = client(world.a)
    committed(api, checked(api, "suppliers", SUPPLIERS)["id"])
    assert count(world.b.tenant, "suppliers") == before
    assert audit_events(world.b.tenant) == []


# ---- commit and cancel --------------------------------------------------------------------------


def test_a_job_is_committed_once(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    before = count(world.a.tenant, "suppliers")
    committed(api, job["id"])
    for action, code in (("commit", "import_not_ready"), ("cancel", "import_not_cancellable")):
        response = api.post(route(f"import-{action}", job["id"]))
        assert (response.status_code, body(response)["code"]) == (409, code)
    assert count(world.a.tenant, "suppliers") == before + 1
    with tenant_context(world.a.tenant):
        assert not ImportFile.objects.exists()


def test_a_cancelled_job_imports_nothing(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    response = api.post(route("import-cancel", job["id"]))
    assert (response.status_code, body(response)["status"]) == (200, "cancelled")
    assert api.post(route("import-commit", job["id"])).status_code == 409
    with tenant_context(world.a.tenant):
        assert not ImportFile.objects.exists()


@pytest.mark.parametrize("step", ["upload", "commit"])
def test_when_the_queue_is_down_the_job_fails_out_loud(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)

    def down(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("redis is down")

    task = tasks.check_import if step == "upload" else tasks.commit_import
    with monkeypatch.context() as patch:
        patch.setattr(task, "delay", down)
        if step == "upload":
            response = upload(api, "suppliers", SUPPLIERS)
        else:
            response = api.post(route("import-commit", job["id"]))
    assert (response.status_code, body(response)["code"]) == (503, "queue_unavailable")
    with tenant_context(world.a.tenant):
        last = ImportJob.objects.latest("id")
        assert (last.status, last.error_code) == ("failed", "queue_unavailable")
    if step == "commit":  # the checked file is kept, so the same job can be tried again
        assert committed(api, job["id"])["status"] == "succeeded"


# ---- reading ------------------------------------------------------------------------------------


def test_the_errors_of_a_job_are_listed_by_job_in_the_readers_language(world: World) -> None:
    api = client(world.a)
    checked(api, "suppliers", MIXED)
    job = checked(api, "suppliers", MIXED)
    path = route("importerror-list") + f"?job={job['id']}"
    english = api.get(path, HTTP_ACCEPT_LANGUAGE="en").json()
    spanish = api.get(path, HTTP_ACCEPT_LANGUAGE="es").json()
    assert english["count"] == 2 == len(errors(world.a.tenant, job["id"]))
    first = english["results"][0]
    assert (first["row"], first["column"], first["column_label"]) == (3, "name", "Name")
    assert (first["code"], first["message"]) == ("required", "A required value is missing.")
    assert spanish["results"][0]["column_label"] == "Nombre"
    assert spanish["results"][0]["message"] != first["message"]


def test_the_list_filters_and_leaves_out_the_preview(world: World) -> None:
    api = client(world.a)
    job = checked(api, "suppliers", SUPPLIERS)
    found = api.get(route("import-list") + "?entity=suppliers&status=ready").json()
    assert [row["id"] for row in found["results"]] == [job["id"]]
    assert "preview" not in found["results"][0]
    assert api.get(route("import-list") + "?entity=items").json()["count"] == 0
    assert api.get(route("import-list") + "?status=nope").status_code == 400


def test_the_options_describe_every_template(world: World, settings: Any) -> None:
    data = client(world.a, "viewer").get(route("import-list") + "options/").json()
    assert data["max_rows"] == settings.IMPORT_MAX_ROWS
    assert {t["entity"]: [c["key"] for c in t["columns"]] for t in data["templates"]} == HEADERS


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("templates/locations/", 404),
        ("templates/items/?type=xls", 400),
        ("templates/items/?language=fr", 400),
        ("templates/items/?x=1", 400),
    ],
)
def test_template_parameters_are_checked(world: World, path: str, status: int) -> None:
    assert client(world.a).get(route("import-list") + path).status_code == status
