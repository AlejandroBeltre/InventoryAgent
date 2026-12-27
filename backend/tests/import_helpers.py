"""Test-only helpers for the CSV and Excel import (S2-05)."""

from __future__ import annotations

import csv
import io
import json
from typing import Any
from urllib.parse import quote

from audit.models import AuditEvent
from catalog.models import Item, Supplier, SupplierPart
from django.urls import reverse
from history.models import Purchase, Sale, StockRecord
from imports.models import Entity, ImportJob, ImportRowError
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import Side, World

MODELS: dict[str, Any] = {
    "items": Item,
    "suppliers": Supplier,
    "supplier_parts": SupplierPart,
    "sales": Sale,
    "purchases": Purchase,
    "stock": StockRecord,
}
HEADERS: dict[str, list[str]] = {
    "items": [
        "sku",
        "name",
        "stock_unit",
        "net_content_quantity",
        "net_content_unit",
        "is_active",
    ],
    "suppliers": ["name", "is_active"],
    "supplier_parts": [
        "supplier",
        "sku",
        "moq",
        "pack_size",
        "pack_unit",
        "lead_time_days",
        "unit_cost",
        "is_active",
    ],
    "sales": ["date", "sku", "quantity", "unit_price"],
    "purchases": ["ordered_date", "received_date", "supplier", "sku", "quantity", "unit_cost"],
    "stock": ["as_of_date", "sku", "on_hand", "source", "is_stockout"],
}
# A valid row of each entity, for the catalog that `seed_catalog` makes.
GOOD: dict[str, dict[str, str]] = {
    "items": {
        "sku": "NEW-1",
        "name": "New item",
        "stock_unit": "kg",
        "net_content_quantity": "",
        "net_content_unit": "",
        "is_active": "",
    },
    "suppliers": {"name": "New supplier", "is_active": "yes"},
    "supplier_parts": {
        "supplier": "Acme",
        "sku": "I-1",
        "moq": "2.5",
        "pack_size": "1",
        "pack_unit": "box",
        "lead_time_days": "7",
        "unit_cost": "3.25",
        "is_active": "",
    },
    "sales": {"date": "2026-01-02", "sku": "I-1", "quantity": "2.5", "unit_price": ""},
    "purchases": {
        "ordered_date": "2026-01-02",
        "received_date": "2026-01-09",
        "supplier": "Acme",
        "sku": "I-1",
        "quantity": "2.5",
        "unit_cost": "1.5",
    },
    "stock": {
        "as_of_date": "2026-01-02",
        "sku": "I-1",
        "on_hand": "2.5",
        "source": "",
        "is_stockout": "",
    },
}
ENTITIES = list(Entity.values)


def seed_catalog(tenant: Tenant) -> tuple[Item, Supplier]:
    with tenant_context(tenant):
        item: Item = Item.objects.create(sku="I-1", name="Item one", stock_unit="kg")
        supplier: Supplier = Supplier.objects.create(name="Acme")
        return item, supplier


def good(entity: str, **changes: str) -> list[str]:
    row = {**GOOD[entity], **changes}
    return [row[key] for key in HEADERS[entity]]


def csv_bytes(rows: list[list[Any]], delimiter: str = ",") -> bytes:
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter).writerows(rows)
    return out.getvalue().encode()


def xlsx_bytes(rows: list[list[Any]]) -> bytes:
    book = Workbook()
    for row in rows:
        book.active.append([None if value == "" else value for value in row])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def file_bytes(rows: list[list[Any]], file_format: str) -> bytes:
    return csv_bytes(rows) if file_format == "csv" else xlsx_bytes(rows)


def read_xlsx(content: bytes) -> Any:
    return load_workbook(io.BytesIO(content))


def route(name: str, pk: int | None = None) -> str:
    return reverse(f"imports:{name}", kwargs={"pk": pk} if pk is not None else None)


def client(side: Side, role: str = "buyer") -> APIClient:
    return World.client_for(side.users[role])


def upload(
    api: APIClient, entity: str, content: bytes, name: str = "file.csv", **extra: Any
) -> Any:
    """The raw response. In tests the check runs inside the request (eager Celery)."""
    return api.generic(
        "POST",
        f"{route('import-list')}?entity={entity}",
        content,  # type: ignore[arg-type]  # the client sends bytes as they are
        content_type="application/octet-stream",
        HTTP_X_FILE_NAME=quote(name),
        **extra,
    )


def body(response: Any) -> Any:
    return json.loads(response.content)


def checked(
    api: APIClient, entity: str, content: bytes, name: str = "file.csv", **extra: Any
) -> Any:
    """Upload, require success, and return the job as the API shows it."""
    response = upload(api, entity, content, name, **extra)
    assert response.status_code == 201, response.content
    return body(response)


def committed(api: APIClient, job_id: int) -> Any:
    response = api.post(route("import-commit", job_id))
    assert response.status_code == 202, response.content
    return body(response)


def errors(tenant: Tenant, job_id: int) -> list[tuple[int, str, str]]:
    with tenant_context(tenant):
        return list(
            ImportRowError.objects.filter(job_id=job_id).values_list("row", "column", "code")
        )


def count(tenant: Tenant, entity: str) -> int:
    with tenant_context(tenant):
        return int(MODELS[entity].objects.count())


def get_job(tenant: Tenant, job_id: int) -> ImportJob:
    with tenant_context(tenant):
        job: ImportJob = ImportJob.objects.get(pk=job_id)
        return job


def audit_events(tenant: Tenant, prefix: str = "import.") -> list[AuditEvent]:
    with tenant_context(tenant):
        return list(AuditEvent.objects.filter(event_type__startswith=prefix).order_by("id"))
