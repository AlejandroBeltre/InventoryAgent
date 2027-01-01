"""S6-05 (FR-A5, AC-8): the audit log as a CSV file, and a full flow of which no step is missing.

Reads across tenants are also in the production registry (tests/harness/endpoints.py)."""

from __future__ import annotations

import csv
import io
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from accounts.models import User
from audit import export
from audit.models import AuditEvent
from audit.services import record_event
from catalog.models import Supplier
from django.db import transaction
from django.urls import reverse
from rest_framework.test import APIClient
from support.services import delete_records
from tenants.context import tenant_context
from tenants.models import Tenant

from core.downloads import spreadsheet_safe_json
from tests.dates import this_monday
from tests.harness.world import PASSWORD, Side, World
from tests.import_helpers import HEADERS, checked, committed, csv_bytes
from tests.mfa_helpers import authed, enable_mfa

URL = reverse("audit:export")
NOBODY = "System or not signed in"
COLUMNS = [
    "Event number",
    "Date and time (UTC)",
    "Event",
    "Done by",
    "User number",
    "Support operator (name not verified)",
    "Record type",
    "Record number",
    "Group",
    "Details (JSON)",
]


def read(response: Any) -> list[list[str]]:
    assert response.status_code == 200, response.content
    content = b"".join(response.streaming_content)
    assert int(response["Content-Length"]) == len(content)
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"), newline="")))


def exported(api: APIClient) -> list[dict[str, str]]:
    header, *rows = read(api.get(URL))
    assert header == COLUMNS
    return [dict(zip(header, row, strict=True)) for row in rows]


def admin(world: World) -> APIClient:
    return World.client_for(world.a.users["admin"])


def record(tenant: Tenant, actor: User | None = None, **values: Any) -> AuditEvent:
    with tenant_context(tenant), transaction.atomic():
        return record_event(actor=actor, **{"event_type": "test.happened", **values})


# ---- the file -----------------------------------------------------------------------------------


def test_each_event_is_one_line_with_everything_it_holds(world: World) -> None:
    buyer = world.a.users["buyer"]
    payload = {"b": [1, None, "ñ"], "a": {"old": "2.50", "new": "-3"}}
    event = record(
        world.a.tenant, buyer, target=world.a.item, payload=payload, correlation_id="group-1"
    )
    record(world.b.tenant)
    response = admin(world).get(URL, HTTP_ACCEPT="text/csv")
    assert response["Content-Type"] == "text/csv"
    day = event.created_at.date().isoformat()
    assert response["Content-Disposition"] == f'attachment; filename="audit-log-{day}.csv"'
    assert response["Cache-Control"] == "no-store"
    assert response["X-Content-Type-Options"] == "nosniff"
    header, *_others, row = read(response)
    assert header == COLUMNS
    assert row[:-1] == [
        str(event.pk),
        event.created_at.isoformat(timespec="microseconds"),
        "test.happened",
        buyer.email,
        str(buyer.pk),
        "",
        "catalog.Item",
        str(event.target_id),
        "group-1",
    ]
    assert json.loads(row[-1]) == payload


def test_support_is_never_shown_as_the_system(world: World) -> None:
    with tenant_context(world.a.tenant):
        supplier = Supplier.objects.create(name="Unused")
    delete_records(
        tenant_slug="a",
        kind="supplier",
        ids=[supplier.pk],
        reason="The client asked for it",
        ticket="T-1",
        operator="=Ana",
        apply=True,
    )
    record(world.a.tenant)
    deleted, system = exported(admin(world))[-2:]
    name = "Support operator (name not verified)"
    assert deleted["Event"] == "supplier.deleted"
    assert (deleted["Done by"], deleted["User number"], deleted[name]) == ("Support", "", "'=Ana")
    assert (system["Done by"], system[name]) == (NOBODY, "")


def test_the_headers_are_in_the_callers_language(world: World) -> None:
    record(world.a.tenant)
    header, *_others, row = read(admin(world).get(URL, HTTP_ACCEPT_LANGUAGE="es"))
    assert header[5] == "Operador de soporte (nombre no verificado)"
    assert row[3] == "Sistema o sin iniciar sesión"
    assert not set(header) & set(COLUMNS)


@pytest.mark.parametrize("role", ["buyer", "approver", "viewer"])
def test_only_an_administrator_exports(world: World, role: str) -> None:
    response = World.client_for(world.a.users[role]).get(URL, HTTP_ACCEPT="text/csv")
    assert (response.status_code, response.json()["code"]) == (403, "permission_denied")


def test_the_log_cannot_be_written_through_the_route(world: World) -> None:
    for method in ("post", "put", "patch", "delete"):
        assert getattr(admin(world), method)(URL).status_code == 405


def test_a_long_log_is_read_in_chunks(
    world: World, monkeypatch: pytest.MonkeyPatch, django_assert_max_num_queries: Any
) -> None:
    monkeypatch.setattr(export, "CHUNK", 3)
    events = [record(world.a.tenant).pk for _ in range(10)]
    api = admin(world)
    with django_assert_max_num_queries(8):
        rows = exported(api)
    assert [int(row["Event number"]) for row in rows][-10:] == events


def test_a_failure_on_the_way_is_an_error_and_not_a_shorter_file(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    record(world.a.tenant)
    record(world.a.tenant, payload={"bad": True})

    def broken(payload: Any) -> str:
        if payload:
            raise ZeroDivisionError
        return spreadsheet_safe_json(payload)

    monkeypatch.setattr("audit.export.spreadsheet_safe_json", broken)
    with pytest.raises(ZeroDivisionError):
        admin(world).get(URL)


@pytest.mark.parametrize(
    ("value", "cell"),
    [
        ({"a": "=1+1"}, r'{"a": "\u003d1+1"}'),
        ({"a": "x;=1"}, r'{"a": "x;\u003d1"}'),
        ({"a": "x, '@b"}, r"""{"a": "x, '\u0040b"}"""),
        ({"=a": ["+1+1", "-x"]}, r'{"\u003da": ["\u002b1+1", "\u002dx"]}'),
        ({"a": ["-3.5", -3, "2026-01-04", "a=b"]}, '{"a": ["-3.5", -3, "2026-01-04", "a=b"]}'),
        ({"a": 'say "=1"; \\'}, r'{"a": "say \"=1\"; \\"}'),
    ],
)
def test_json_in_a_cell_starts_no_formula_and_keeps_its_value(value: Any, cell: str) -> None:
    assert spreadsheet_safe_json(value) == cell
    assert json.loads(cell) == value


# ---- the full flow (AC-1, AC-8) -----------------------------------------------------------------


def run_the_flow(side: Side) -> tuple[list[tuple[str, str, str, str]], APIClient]:
    """Import, forecast, propose, approve, print and mark as ordered, through the API only.

    Returns what the log must have for it, in order, as (event, who, record type, record number),
    and the client of an administrator."""
    users = side.users
    secrets = {role: enable_mfa(users[role]) for role in ("approver", "admin")}
    buyer = World.client_for(users["buyer"])
    steps: list[tuple[str, str, str, str]] = []

    def step(event: str, role: str, model: str, pk: Any) -> None:
        steps.append((event, users[role].email if role else NOBODY, model, str(pk)))

    weeks = [this_monday() - timedelta(weeks=back) for back in range(20, 0, -1)]
    files: dict[str, list[list[Any]]] = {
        "items": [["FLOW-1", "Flow item", "unit", "", "", ""]],
        "suppliers": [["Flow supplier", ""]],
        "supplier_parts": [["Flow supplier", "FLOW-1", "1", "12", "box", "7", "2.50", ""]],
        "sales": [[day, "FLOW-1", 10 + i % 3, ""] for i, day in enumerate(weeks)],
        "stock": [[day, "FLOW-1", 5, "", ""] for day in weeks],
    }
    for entity, rows in files.items():
        job = checked(buyer, entity, csv_bytes([HEADERS[entity], *rows]))
        done = committed(buyer, job["id"])
        job = buyer.get(reverse("imports:import-detail", args=[done["id"]])).json()
        assert job["status"] == "succeeded", job
        for event, role in (
            ("uploaded", "buyer"),
            ("checked", ""),
            ("commit_requested", "buyer"),
            ("rows_created", "buyer"),
            ("completed", "buyer"),
        ):
            step(f"import.{event}", role, "imports.ImportJob", job["id"])

    run = buyer.post(reverse("forecasts:forecastrun-list"))
    assert (run.status_code, run.json()["status"]) == (202, "succeeded"), run.content
    step("forecast_run.requested", "buyer", "forecasts.ForecastRun", run.json()["id"])
    step("forecast.created", "buyer", "", "")
    step("forecast_run.completed", "buyer", "forecasts.ForecastRun", run.json()["id"])

    made = buyer.post(reverse("proposals:proposalrun-list"))
    assert made.status_code == 201, made.content
    listed = buyer.get(reverse("proposals:proposal-list"), {"run": made.json()["id"]})
    (proposal,) = listed.json()["results"]
    order = ("proposals.Proposal", proposal["id"])
    step("item_plan.created", "buyer", "", "")
    step("proposal.created", "buyer", *order)
    step("proposal_line.created", "buyer", *order)
    step("risk_check.created", "buyer", *order)
    step("proposal_run.completed", "buyer", "proposals.ProposalRun", made.json()["id"])

    def act(api: APIClient, verb: str, body: dict[str, Any]) -> None:
        url = reverse(f"proposals:proposal-{verb}", args=[proposal["id"]])
        response = api.post(url, body, format="json")
        assert response.status_code == 200, response.content

    approver, _ = authed(users["approver"].email, PASSWORD, secrets["approver"])
    step("auth.login_succeeded", "approver", "accounts.User", users["approver"].pk)
    step("mfa.verify_succeeded", "approver", "accounts.User", users["approver"].pk)
    shown = approver.get(reverse("proposals:proposal-detail", args=[proposal["id"]])).json()
    seen = {"content_hash": shown["content_hash"]}
    act(approver, "approve", {**seen, "revision": shown["revision"], "reason": "Needed"})
    step("proposal.approved", "approver", *order)

    pdf = buyer.get(reverse("proposals:proposal-pdf", args=[proposal["id"]]))
    assert pdf.status_code == 200, pdf.content
    step("proposal.pdf_created", "buyer", *order)
    act(buyer, "mark-ordered", {**seen, "order_reference": "PO-1"})
    step("proposal.ordered", "buyer", *order)
    return steps, authed(users["admin"].email, PASSWORD, secrets["admin"])[0]


def test_every_step_of_the_full_flow_is_in_the_export_of_its_tenant(
    world: World, settings: Any, tmp_path: Path
) -> None:
    settings.ORDER_PDF_DIR = str(tmp_path)
    flows = [(side, *run_the_flow(side)) for side in (world.a, world.b)]
    numbers: set[str] = set()
    for side, steps, api in flows:
        rows = exported(api)
        log = [
            (row["Event"], row["Done by"], row["Record type"], row["Record number"]) for row in rows
        ]
        rest = iter(log)
        for expected in steps:
            assert expected in rest, f"{expected} is missing, or not in its place, in {log}"
        # Not only these: the file has every event of the tenant, and none of the other.
        with tenant_context(side.tenant):
            stored = AuditEvent.objects.values_list("pk", "payload")
            assert {
                int(row["Event number"]): json.loads(row["Details (JSON)"]) for row in rows
            } == (dict(stored))
        assert len(rows) == len({row["Event number"] for row in rows}) > len(steps)
        assert numbers.isdisjoint(row["Event number"] for row in rows)
        numbers |= {row["Event number"] for row in rows}
