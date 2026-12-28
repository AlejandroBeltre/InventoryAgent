"""S2-22: support-only soft delete. What users see, what the models refuse, the support procedure,
its audit trail, the database trigger and the race it closes."""

from __future__ import annotations

import ast
import re
import threading
from datetime import date
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from audit.models import AuditEvent
from catalog.models import Category, Item, Location, Supplier, SupplierPart
from catalog.views import CatalogViewSet
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import DatabaseError, IntegrityError, connection, models, transaction
from django.test.utils import isolate_apps
from django.utils import timezone
from forecasts.models import ForecastRun
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from history.services import get_default_location, validate_record
from support import services
from support.services import (
    RECORD_MODELS,
    SupportRefused,
    delete_records,
    list_deleted,
    restore_records,
)
from tenants.checks import check_soft_deletable_model
from tenants.context import tenant_context
from tenants.exceptions import SoftDeleteViolation, TenantContextMissing, TenantScopingError
from tenants.models import Tenant, TenantOwnedModel
from tenants.soft_delete import SoftDeletableModel

from tests.harness.world import World
from tests.test_membership_ban import account_ban_offenders

BACKEND = Path(__file__).resolve().parents[1]
POSTGRES = pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL only")
TODAY = date(2026, 1, 5)
WHY = {"reason": "Client asked to remove a test row", "ticket": "SUP-1", "operator": "Dana Support"}
PATHS = {
    "item": "/api/items/",
    "supplier": "/api/suppliers/",
    "supplierpart": "/api/supplier-parts/",
    "sale": "/api/sales/",
    "purchase": "/api/purchases/",
    "stockrecord": "/api/stock-records/",
    "stockadjustment": "/api/stock-adjustments/",
    "stockoutperiod": "/api/stockout-periods/",
}


def make_rows(tenant: Tenant) -> dict[str, Any]:
    """One live row of every kind; the purchase uses the part, everything uses the item."""
    with tenant_context(tenant):
        location = get_default_location()
        item = Item.objects.create(sku="SOFT-1", name="Rice", stock_unit="unit")
        supplier = Supplier.objects.create(name="Acme Soft")
        part = SupplierPart.objects.create(
            supplier=supplier, item=item, pack_unit="box", lead_time_days=3, unit_cost="1"
        )
        at = {"item": item, "location": location}
        return {
            "item": item,
            "supplier": supplier,
            "supplierpart": part,
            "sale": Sale.objects.create(date=TODAY, quantity=2, **at),
            "purchase": Purchase.objects.create(
                supplier=supplier, supplier_part=part, ordered_date=TODAY, quantity=5,
                unit_cost="2", **at,
            ),
            "stockrecord": StockRecord.objects.create(as_of_date=TODAY, on_hand=4, **at),
            "stockadjustment": StockAdjustment.objects.create(
                date=TODAY, delta=-1, reason="damage", **at
            ),
            "stockoutperiod": StockoutPeriod.objects.create(start_date=TODAY, **at),
        }  # fmt: skip


HISTORY = ["sale", "purchase", "stockrecord", "stockadjustment", "stockoutperiod"]
UNIQUE_KINDS = ["item", "supplier", "supplierpart", "stockrecord", "stockoutperiod"]
CHILDREN_FIRST = [*HISTORY, "supplierpart", "item", "supplier"]


def remove(tenant: Tenant, record_kind: str, *rows: Any, **kw: Any) -> services.SupportReport:
    ids = [row.pk for row in rows]
    return delete_records(
        **{"tenant_slug": tenant.slug, "kind": record_kind, "ids": ids, "apply": True, **WHY, **kw}
    )


def restore(tenant: Tenant, record_kind: str, *rows: Any, **kw: Any) -> services.SupportReport:
    ids = [row.pk for row in rows]
    return restore_records(
        **{"tenant_slug": tenant.slug, "kind": record_kind, "ids": ids, "apply": True, **WHY, **kw}
    )


def events(tenant: Tenant) -> list[AuditEvent]:
    with tenant_context(tenant):
        found = AuditEvent.objects.all()
        return [e for e in found if e.event_type.endswith((".deleted", ".restored"))]


def refused(code: str, call: Any, *args: Any, **kw: Any) -> str:
    with pytest.raises(SupportRefused) as caught:
        call(*args, **kw)
    assert caught.value.code == code
    return str(caught.value)


# ---- what a client sees ---------------------------------------------------------------------


@pytest.mark.parametrize("kind", CHILDREN_FIRST)
def test_a_deleted_record_is_gone_from_the_api_and_comes_back(world: World, kind: str) -> None:
    tenant = world.a.tenant
    rows = make_rows(tenant)
    client = World.client_for(world.a.users["admin"])
    needed = CHILDREN_FIRST[: CHILDREN_FIRST.index(kind)] if kind not in HISTORY else []
    for child in needed:
        remove(tenant, child, rows[child])
    detail = f"{PATHS[kind]}{rows[kind].pk}/"
    before, count = client.get(detail).json(), client.get(PATHS[kind]).json()["count"]

    remove(tenant, kind, rows[kind])
    assert client.get(detail).status_code == 404
    assert client.patch(detail, {}, format="json").status_code == 404
    assert client.get(PATHS[kind]).json()["count"] == count - 1
    assert client.delete(detail).status_code == 405  # users still have no delete

    restore(tenant, kind, rows[kind])
    assert client.get(detail).json() == before
    assert client.get(PATHS[kind]).json()["count"] == count


def test_a_deleted_parent_is_the_same_answer_as_one_that_never_existed(world: World) -> None:
    tenant = world.a.tenant
    with tenant_context(tenant):
        item = Item.objects.create(sku="GONE", name="x", stock_unit="unit")
    remove(tenant, "item", item)
    client = World.client_for(world.a.users["admin"])
    sale = {"date": "2026-01-05", "quantity": "1", "use_default_location": True}
    gone = client.post(PATHS["sale"], {**sale, "item": item.pk}, format="json")
    never = client.post(PATHS["sale"], {**sale, "item": 999_999_999}, format="json")
    assert gone.status_code == never.status_code == 400
    assert gone.json() == never.json()


def test_a_sku_can_be_used_again_and_then_blocks_the_restore(world: World) -> None:
    tenant = world.a.tenant
    with tenant_context(tenant):
        old = Item.objects.create(sku="AGAIN", name="old", stock_unit="unit")
    remove(tenant, "item", old)
    client = World.client_for(world.a.users["admin"])
    body = {"sku": "AGAIN", "name": "new", "stock_unit": "unit"}
    created = client.post(PATHS["item"], body, format="json")
    assert created.status_code == 201 and created.json()["id"] != old.pk
    assert client.post(PATHS["item"], body, format="json").status_code == 400  # live duplicate

    mark = len(events(tenant))
    refused("conflict", restore, tenant, "item", old)
    assert len(events(tenant)) == mark
    with tenant_context(tenant):
        assert Item.objects.get(sku="AGAIN").name == "new"


@pytest.mark.parametrize(
    "kind", ["item", "supplier", "supplierpart", "stockrecord", "stockoutperiod"]
)
def test_validation_reports_a_live_duplicate_and_ignores_a_deleted_one(
    world: World, kind: str
) -> None:
    """validate_record is what the import uses: a readable message with the code `unique`."""
    tenant = world.a.tenant
    row = make_rows(tenant)[kind]
    with tenant_context(tenant):
        copy = type(row).objects.get(pk=row.pk)
        copy.pk, copy._state.adding = None, True
        with pytest.raises(ValidationError) as caught:
            validate_record(copy)
        errors = [e for group in caught.value.error_dict.values() for e in group]
        assert [e.code for e in errors] == ["unique"]
        assert "already" in errors[0].messages[0]
        for name in ("stockrecord", "stockoutperiod"):  # only the bare rows are deletable here
            if kind == name:
                remove(tenant, kind, row)
                validate_record(copy)
                copy.save()


# ---- what the models refuse -----------------------------------------------------------------


def test_every_client_record_model_is_covered() -> None:
    soft = {m for m in apps.get_models() if issubclass(m, SoftDeletableModel)}
    assert soft == set(RECORD_MODELS.values())
    data = {
        m
        for app in ("catalog", "history", "forecasts")
        for m in apps.get_app_config(app).get_models()
    }
    # Every tenant needs its default location, a category is renamed or deactivated instead, and a
    # forecast run is a job, not a client record.
    assert data - soft == {Location, Category, ForecastRun}


def test_nothing_outside_support_can_erase_or_mark_a_record(world: World) -> None:
    sale = make_rows(world.a.tenant)["sale"]
    now = timezone.now()
    with tenant_context(world.a.tenant):
        total = Sale.objects.count()
        attempts: list[Any] = [
            lambda: sale.delete(),
            lambda: Sale.objects.all().delete(),
            lambda: Sale.objects.all()._raw_delete("default"),
            lambda: Sale.objects.all_tenants().delete(),
            lambda: Sale.objects.with_deleted().delete(),
            lambda: sale.item.sales.all().delete(),
            lambda: Sale.objects.update(deleted_at=now),
            lambda: Sale.objects.all_tenants().update(deleted_at=now),
            lambda: Sale.objects.bulk_update([sale], ["deleted_at"]),
            lambda: Sale.objects.create(
                date=TODAY, item=sale.item, location=sale.location, quantity=1, deleted_at=now
            ),
            lambda: Sale.objects.bulk_create(
                [
                    Sale(
                        date=TODAY,
                        item=sale.item,
                        location=sale.location,
                        quantity=1,
                        deleted_at=now,
                    )
                ]
            ),
        ]
        for attempt in attempts:
            with pytest.raises(SoftDeleteViolation):
                attempt()
        sale.deleted_at = now
        with pytest.raises(SoftDeleteViolation):
            sale.save()
        assert Sale.objects.count() == Sale.objects.with_deleted().count() == total


@pytest.mark.parametrize("manager", ["objects", "with_deleted", "all_tenants"])
def test_an_upsert_cannot_rewrite_a_deleted_or_foreign_row(world: World, manager: str) -> None:
    sale = make_rows(world.a.tenant)["sale"]
    remove(world.a.tenant, "sale", sale)
    with tenant_context(world.a.tenant):
        rows = Sale.objects.all() if manager == "objects" else getattr(Sale.objects, manager)()
        sale.quantity = 99
        with pytest.raises(TenantScopingError):
            rows.bulk_create(
                [sale], update_conflicts=True, update_fields=["quantity"], unique_fields=["id"]
            )
        assert Sale.objects.with_deleted().get(pk=sale.pk).quantity == 2


@pytest.mark.parametrize("kind", ["sale", "purchase", "supplierpart"])
def test_a_parent_deleted_between_validation_and_save_is_a_400(
    world: World, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = world.a.tenant
    with tenant_context(tenant):
        item = Item.objects.create(sku="RACED", name="x", stock_unit="unit")
        supplier = Supplier.objects.create(name="Raced")
    bodies: dict[str, dict[str, Any]] = {
        "sale": {"date": "2026-01-05", "quantity": "1", "use_default_location": True},
        "purchase": {
            "supplier": supplier.pk, "ordered_date": "2026-01-05", "quantity": "1",
            "unit_cost": "1", "use_default_location": True,
        },
        "supplierpart": {
            "supplier": supplier.pk, "pack_unit": "box", "lead_time_days": 1, "unit_cost": "1",
        },
    }  # fmt: skip
    save = CatalogViewSet._save

    def delete_then_save(self: Any, serializer: Any) -> Any:
        remove(tenant, "item", item)  # the serializer has already accepted the item
        return save(self, serializer)

    monkeypatch.setattr(CatalogViewSet, "_save", delete_then_save)
    client = World.client_for(world.a.users["admin"])
    response = client.post(PATHS[kind], {**bodies[kind], "item": item.pk}, format="json")
    assert response.status_code == 400
    assert response.json()["errors"]["item"][0]["code"] in {"does_not_exist", "invalid"}


def test_a_stale_instance_cannot_write_to_or_revive_a_deleted_row(world: World) -> None:
    tenant = world.a.tenant
    sale = make_rows(tenant)["sale"]
    remove(tenant, "sale", sale)
    with tenant_context(tenant):
        with pytest.raises(IntegrityError), transaction.atomic():
            sale.save()  # updates no live row, then the insert hits the primary key
        with pytest.raises(DatabaseError), transaction.atomic():
            sale.save(update_fields=["quantity"])
        with pytest.raises(Sale.DoesNotExist):
            sale.refresh_from_db()
        assert Sale.objects.filter(pk=sale.pk).update(quantity=9) == 0
        assert not sale.item.sales.exists()


def test_with_deleted_stays_inside_the_tenant(world: World) -> None:
    row = make_rows(world.a.tenant)["sale"]
    remove(world.a.tenant, "sale", row)
    with tenant_context(world.a.tenant):
        assert Sale.objects.with_deleted().filter(pk=row.pk).exists()
        assert not Sale.objects.all_tenants().filter(pk=row.pk).exists()
        with pytest.raises(TenantScopingError):
            row.item.sales.with_deleted()
    with tenant_context(world.b.tenant):
        assert not Sale.objects.with_deleted().filter(pk=row.pk).exists()
    with pytest.raises(TenantContextMissing):
        Sale.objects.with_deleted()


def test_only_support_services_reaches_deleted_rows() -> None:
    """`with_deleted` and the marker are named nowhere else, and no view, serializer, url or task
    imports the support app."""
    skip = {"tests", "migrations", ".venv", "venv", "__pycache__"}
    marker_ok = {
        "support/services.py",
        "support/management/commands/support_record.py",  # prints it
        "tenants/soft_delete.py",
        "catalog/views.py",  # AUDIT_EXCLUDE
    }
    offenders = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND)
        if skip & set(rel.parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            text = node.value if isinstance(node, ast.Constant) else None
            named = getattr(node, "attr", None) or getattr(node, "arg", None) or text
            if not isinstance(named, str) or " " in named:
                named = ""  # prose
            if named == "with_deleted" and rel.as_posix() != "support/services.py":
                offenders.append(f"{rel}: with_deleted")
            if named.startswith("deleted_at") and rel.as_posix() not in marker_ok:
                offenders.append(f"{rel}: {named}")
            if isinstance(node, ast.ImportFrom | ast.Import) and rel.parts[0] != "support":
                module = getattr(node, "module", None) or ""
                names = [module, *(alias.name for alias in node.names)]
                if any(n == "support" or n.startswith("support.") for n in names):
                    offenders.append(f"{rel}: imports support")
    assert offenders == []


REVERSE_NAMES = {
    relation.get_accessor_name() or ""
    for model in RECORD_MODELS.values()
    for relation in model._meta.related_objects
}
_JOINING_CALLS = {"Count", "Sum", "Avg", "Max", "Min", "F", "FilteredRelation"}
_JOINING_CALLS |= {"Q", "get", "values", "values_list", "order_by", "exclude", "filter", "annotate"}


def reverse_joins(source: str) -> list[str]:
    """Lookups that cross from a parent to its history without a manager, so they would see
    deleted rows: `sales__date`, `item__sales`, `Count("sales")`."""

    def crosses(lookup: str) -> bool:
        return "__" in lookup and bool(REVERSE_NAMES & set(lookup.lstrip("-").split("__")))

    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword) and node.arg and crosses(node.arg):
            found.append(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if " " not in node.value and crosses(node.value):
                found.append(node.value)
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in _JOINING_CALLS:
                bare = [getattr(a, "value", None) for a in node.args]
                bare += [k.arg for k in node.keywords]
                found += [b for b in bare if isinstance(b, str) and b.lstrip("-") in REVERSE_NAMES]
    return found


def test_no_query_joins_from_a_parent_to_its_deletable_children() -> None:
    assert {"sales", "purchases", "stock_records", "parts", "supplier_parts"} <= REVERSE_NAMES
    skip = {"tests", "migrations", ".venv", "venv", "__pycache__"}
    offenders = {
        str(path.relative_to(BACKEND)): joins
        for path in BACKEND.rglob("*.py")
        if not skip & set(path.relative_to(BACKEND).parts)
        and (joins := reverse_joins(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


@pytest.mark.parametrize(
    "source",
    [
        "Item.objects.filter(sales__date=1)",
        "Item.objects.filter(**{'sales__date': 1})",
        "Item.objects.annotate(n=Count('sales'))",
        "Item.objects.annotate(n=models.Max('stock_records__as_of_date'))",
        "Supplier.objects.order_by('-parts__item__sales__date')",
        "Item.objects.filter(sales=None)",
        "Item.objects.filter(Q(sales=1))",
        "Item.objects.values('purchases')",
    ],
)
def test_the_join_scan_sees_the_usual_forms(source: str) -> None:
    assert reverse_joins(source)


def test_support_services_uses_its_ban_exemption_for_introspection_only() -> None:
    """The file is exempt from the account-model ban; this pins what it uses of that."""
    source = (BACKEND / "support/services.py").read_text(encoding="utf-8")
    allowed = (
        "attribute ._meta",
        "attribute .model on a non-self object",
        "attribute ._default_manager",
        "getattr() with a non-literal attribute name",
    )
    hits = account_ban_offenders(source, "support/services.py")
    assert [h for h in hits if not h.endswith(allowed)] == []


@isolate_apps("tests.testapp")
def test_the_system_check_rejects_a_model_that_would_leak_or_count_deleted_rows() -> None:
    class Bad(SoftDeletableModel):
        plain = models.Manager()  # declared first, becomes the default manager
        name = models.CharField(max_length=5)

        class Meta(SoftDeletableModel.Meta):
            app_label = "testapp"
            constraints = [models.UniqueConstraint(fields=["tenant", "name"], name="u")]

    problems = [e.msg for e in check_soft_deletable_model(Bad)]
    assert len(problems) == 2 and "default manager" in problems[0] and "LIVE" in problems[1]
    for model in RECORD_MODELS.values():
        assert check_soft_deletable_model(model) == []


# ---- the procedure --------------------------------------------------------------------------


def test_deletion_and_restore_are_audited_in_the_tenants_log(world: World) -> None:
    tenant = world.a.tenant
    rows = make_rows(tenant)
    with tenant_context(tenant):
        second = Sale.objects.create(
            date=TODAY, item=rows["item"], location=rows["sale"].location, quantity=7
        )
    done = remove(tenant, "sale", rows["sale"], second)
    first_event, second_event = events(tenant)
    assert {first_event.event_type, second_event.event_type} == {"sale.deleted"}
    assert [first_event.target_id, second_event.target_id] == [str(rows["sale"].pk), str(second.pk)]
    assert first_event.actor_id is None  # declared, not authenticated
    assert first_event.correlation_id == second_event.correlation_id == done.correlation_id
    payload = first_event.payload
    assert (payload["reason"], payload["ticket"]) == (WHY["reason"], WHY["ticket"])
    assert payload["declared_operator"] == WHY["operator"]
    assert payload["before"]["quantity"] == "2.000" and payload["before"]["id"] == rows["sale"].pk

    restore(tenant, "sale", second)
    last = events(tenant)[-1]
    assert (last.event_type, last.target_id) == ("sale.restored", str(second.pk))
    assert last.payload["after"]["quantity"] == "7.000" and last.payload["deleted_at"]
    assert events(world.b.tenant) == []


def test_a_dry_run_shows_the_records_and_writes_nothing(world: World) -> None:
    tenant = world.a.tenant
    sale = make_rows(tenant)["sale"]
    report = remove(tenant, "sale", sale, apply=False)
    assert not report.applied and report.records[0].values["id"] == sale.pk
    with tenant_context(tenant):
        assert Sale.objects.filter(pk=sale.pk).exists()
    assert events(tenant) == []
    refused("not_deleted", restore, tenant, "sale", sale, apply=False)


def test_a_record_in_use_is_refused_with_the_counts(world: World) -> None:
    tenant = world.a.tenant
    rows = make_rows(tenant)
    text = refused("in_use", remove, tenant, "item", rows["item"])
    for kind in ("supplierpart", *HISTORY):
        assert f"1 {kind}" in text
    assert "1 purchase" in refused("in_use", remove, tenant, "supplierpart", rows["supplierpart"])
    assert events(tenant) == []
    for kind in CHILDREN_FIRST:  # children first, it all goes
        remove(tenant, kind, rows[kind])
    refused("parent_deleted", restore, tenant, "supplierpart", rows["supplierpart"])
    for kind in reversed(CHILDREN_FIRST):
        restore(tenant, kind, rows[kind])


def test_one_bad_id_stops_the_whole_run(world: World) -> None:
    tenant = world.a.tenant
    mine, theirs = make_rows(tenant)["sale"], make_rows(world.b.tenant)["sale"]
    text = refused("not_found", remove, tenant, "sale", mine, theirs)
    assert str(theirs.pk) in text  # another tenant's id is simply not there
    with tenant_context(tenant):
        assert Sale.objects.filter(pk=mine.pk).exists()
    with tenant_context(world.b.tenant):
        assert Sale.objects.filter(pk=theirs.pk).exists()
    remove(tenant, "sale", mine)
    refused("already_deleted", remove, tenant, "sale", mine)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"reason": "too short"}, "invalid_reason"),
        ({"reason": " " * 20}, "invalid_reason"),
        ({"reason": "x" * 501}, "invalid_reason"),
        ({"reason": "a hidden \u202e direction change"}, "invalid_reason"),
        ({"ticket": ""}, "invalid_ticket"),
        ({"operator": ""}, "invalid_operator"),
        ({"operator": "Dana\nSupport"}, "invalid_operator"),
        ({"tenant_slug": "nope"}, "tenant_not_found"),
        ({"kind": "location"}, "unknown_kind"),
        ({"ids": []}, "invalid_ids"),
        ({"ids": list(range(1, 102))}, "invalid_ids"),
    ],
)
def test_the_evidence_is_required(world: World, change: dict[str, Any], code: str) -> None:
    sale = make_rows(world.a.tenant)["sale"]
    refused(code, remove, world.a.tenant, "sale", sale, **change)
    assert events(world.a.tenant) == []


def test_a_failed_audit_write_undoes_the_deletion(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sale = make_rows(world.a.tenant)["sale"]

    def fail(**kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit down"):  # the service's own transaction
        remove(world.a.tenant, "sale", sale)
    with tenant_context(world.a.tenant):
        assert Sale.objects.filter(pk=sale.pk).exists()


def test_ordinary_audit_events_do_not_carry_the_marker(world: World) -> None:
    client = World.client_for(world.a.users["admin"])
    client.post(PATHS["supplier"], {"name": "Plain"}, format="json")
    with tenant_context(world.a.tenant):
        event = AuditEvent.objects.filter(event_type="supplier.created").last()
        assert event is not None and "deleted_at" not in event.payload["after"]


def test_the_command_end_to_end(world: World) -> None:
    sale = make_rows(world.a.tenant)["sale"]

    def run(action: str, *extra: str) -> str:
        out = StringIO()
        call_command(
            "support_record", action, "--tenant", "a", "--kind", "sale", *extra, stdout=out
        )
        return out.getvalue()

    why = ["--id", str(sale.pk), "--reason", WHY["reason"], "--ticket", "T1", "--operator", "Dana"]
    assert "DRY RUN" in run("delete", *why)
    assert "records: 0" in run("list-deleted")
    assert "DONE: delete" in run("delete", *why, "--apply")
    assert f"sale {sale.pk} deleted: 20" in run("list-deleted")
    with pytest.raises(CommandError, match="already_deleted"):
        run("delete", *why, "--apply")
    with pytest.raises(CommandError, match="invalid_reason"):
        run("restore", "--id", str(sale.pk), "--apply")
    assert "DONE: restore" in run("restore", *why, "--apply")
    assert list_deleted(tenant_slug="a", kind="sale").records == ()


# ---- the database ---------------------------------------------------------------------------


@POSTGRES
def test_every_reference_to_a_soft_deletable_model_has_the_trigger(db: None) -> None:
    """A new model that points at a client record needs `live_parent_triggers` in its migration."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT t.tgrelid::regclass::text, p.prosrc FROM pg_trigger t "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "WHERE t.tgname LIKE '%%_live_parents' AND t.tgenabled = 'O'"
        )
        sources = dict(cursor.fetchall())
    for model in apps.get_models():
        for field in model._meta.concrete_fields:
            parent = field.related_model
            if isinstance(parent, type) and issubclass(parent, SoftDeletableModel):
                assert issubclass(model, TenantOwnedModel)
                check = f"FROM {parent._meta.db_table} WHERE id = NEW.{field.column} "
                assert check in sources.get(model._meta.db_table, ""), f"{model} {field}"


def test_the_grants_script_lists_exactly_the_client_tables() -> None:
    """S2-37: the app role gets no DELETE on them. CI proves the effect with
    .github/scripts/check-client-tables-no-delete.sh."""
    sql = (BACKEND.parent / ".github/scripts/db-grants.sql").read_text(encoding="utf-8")
    listed = re.findall(r"^\\set no_delete_tables '([^']*)'$", sql, flags=re.MULTILINE)
    assert len(listed) == 1
    tables = {m._meta.db_table for m in apps.get_models() if issubclass(m, SoftDeletableModel)}
    # Not client records, but nobody may erase them: the orders and what was decided about them.
    orders = {m._meta.db_table for m in apps.get_app_config("proposals").get_models()}
    assert set(listed[0].split(",")) == tables | orders


@POSTGRES
def test_the_trigger_refuses_a_live_row_with_a_deleted_parent(world: World) -> None:
    tenant = world.a.tenant
    rows = make_rows(tenant)
    with tenant_context(tenant):
        gone = Item.objects.create(sku="GONE", name="x", stock_unit="unit")
    remove(tenant, "item", gone)
    sale = rows["sale"]
    statements = [
        (
            "INSERT INTO history_sale (tenant_id, date, item_id, location_id, quantity) "
            "VALUES (%s, now(), %s, %s, 1)",
            [tenant.pk, gone.pk, sale.location_id],
        ),
        ("UPDATE history_sale SET item_id = %s WHERE id = %s", [gone.pk, sale.pk]),
    ]
    for sql, params in statements:
        with pytest.raises(IntegrityError, match="deleted or missing"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql, params)


@POSTGRES
@pytest.mark.parametrize("child", ["new sale", "new purchase", "restored part"])
def test_a_child_racing_the_deletion_of_its_parent_never_ends_up_orphaned(
    transactional_audit_db: None, child: str
) -> None:
    """Both orders. Deletion first: the child waits, then is refused. Child first: the deletion
    waits, then sees the child and is refused."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    with tenant_context(tenant):
        location = get_default_location()
        first = Item.objects.create(sku="R1", name="r", stock_unit="unit")
        second = Item.objects.create(sku="R2", name="r", stock_unit="unit")
        supplier = Supplier.objects.create(name="S")
        parts = {
            item.pk: SupplierPart.objects.create(
                supplier=supplier, item=item, pack_unit="box", lead_time_days=1, unit_cost="1"
            )
            for item in (first, second)
        }
    remove(tenant, "supplierpart", *parts.values())
    results: list[str] = []

    def waiting() -> bool:
        with connection.cursor() as cursor:
            # Not pg_stat_activity: it is a snapshot that stays frozen inside a transaction.
            cursor.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            return bool(cursor.fetchone()[0])

    def until_waiting(thread: threading.Thread) -> None:
        for _ in range(400):
            if waiting():
                return
            thread.join(0.05)
        raise AssertionError(f"the other transaction never waited for the lock: {results}")

    def in_thread(work: Any) -> threading.Thread:
        def body() -> None:
            try:
                work()
                results.append("done")
            except Exception as exc:
                code = f":{exc.code}" if isinstance(exc, SupportRefused) else ""
                results.append(type(exc).__name__ + code)
            finally:
                connection.close()

        thread = threading.Thread(target=body)
        thread.start()
        return thread

    def add_child(item: Item) -> None:
        with tenant_context(tenant):
            if child == "new sale":
                Sale.objects.create(date=TODAY, item=item, location=location, quantity=1)
            elif child == "new purchase":
                Purchase.objects.create(
                    supplier=supplier, item=item, location=location, ordered_date=TODAY,
                    quantity=1, unit_cost="1",
                )  # fmt: skip
            else:
                restore(tenant, "supplierpart", parts[item.pk])

    with transaction.atomic():
        remove(tenant, "item", first)
        thread = in_thread(lambda: add_child(first))  # its Python check still sees a live item
        until_waiting(thread)
    thread.join(20)
    with transaction.atomic():
        add_child(second)
        thread = in_thread(lambda: remove(tenant, "item", second))
        until_waiting(thread)
    thread.join(20)
    lost = "SupportRefused:conflict" if child == "restored part" else "IntegrityError"
    assert results == [lost, "SupportRefused:in_use"]
    with tenant_context(tenant):
        assert Item.objects.filter(pk=second.pk).exists()
        assert not Sale.objects.filter(item_id=first.pk).exists()
        assert not Purchase.objects.filter(item_id=first.pk).exists()
        assert not SupplierPart.objects.filter(item_id=first.pk).exists()


@POSTGRES
def test_reversing_the_migrations_refuses_while_deleted_rows_exist(
    transactional_audit_db: None,
) -> None:
    from django.db.migrations.executor import MigrationExecutor

    tenant = Tenant.objects.create(name="Rev", slug="rev")
    sale = make_rows(tenant)["sale"]
    remove(tenant, "sale", sale)
    old = [("history", "0003_date_list_indexes"), ("catalog", "0005_decimal_quantities")]
    graph = MigrationExecutor(connection).loader.graph
    latest = [*graph.leaf_nodes("catalog"), *graph.leaf_nodes("history")]
    with pytest.raises(RuntimeError, match="Sale"):
        MigrationExecutor(connection).migrate(old)
    MigrationExecutor(connection).migrate(latest)
    restore(tenant, "sale", sale)
    MigrationExecutor(connection).migrate(old)
    MigrationExecutor(connection).migrate(latest)
    with tenant_context(tenant):
        assert Sale.objects.get(pk=sale.pk).deleted_at is None


def test_the_stock_overview_goes_back_to_the_previous_count(world: World) -> None:
    """S2-08: the overview shows an item's latest count that still exists."""
    tenant = world.a.tenant
    with tenant_context(tenant):
        at = {"location": get_default_location()}
        item = Item.objects.create(sku="SOFT-OV", name="Rice", stock_unit="unit")
        older = StockRecord.objects.create(as_of_date="2026-01-01", on_hand=7, item=item, **at)
        latest = StockRecord.objects.create(as_of_date="2026-02-01", on_hand=3, item=item, **at)

    def shown() -> tuple[Any, Any]:
        viewer = World.client_for(world.a.users["viewer"])
        (row,) = viewer.get("/api/stock-overview/", {"search": "SOFT-OV"}).json()["results"]
        return row["latest_on_hand"], row["latest_count_date"]

    assert shown() == ("3.000", "2026-02-01")
    remove(tenant, "stockrecord", latest)
    assert shown() == ("7.000", "2026-01-01")
    remove(tenant, "stockrecord", older)
    assert shown() == (None, None)
