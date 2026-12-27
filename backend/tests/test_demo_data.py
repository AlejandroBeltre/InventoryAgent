"""S2-10: the generate_demo_data command. Its files must import cleanly, row for row."""

from __future__ import annotations

import csv
import hashlib
import io
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from audit.models import AuditEvent
from audit.services import record_platform_event
from catalog.models import Item, Location, SupplierPart
from django.core.management import call_command
from django.core.management.base import CommandError
from history.models import Purchase, StockRecord
from imports import demo
from imports.models import Entity
from tenants.context import tenant_context
from tenants.models import Tenant

from engine.stockouts import (
    SeriesKey,
    SkuStockHistory,
    Status,
    StockCount,
    derive_sku_stockouts,
)
from engine.synthetic import Archetype
from tests.harness.world import World
from tests.import_helpers import HEADERS, audit_events, checked, client, committed, count

pytestmark = pytest.mark.django_db

ARGS: dict[str, Any] = {
    "catalog": "food",
    "seed": 1,
    "skus": 6,
    "weeks": demo.MIN_WEEKS,
    "end_date": date(2026, 12, 20),
    "language": "es",
}


@pytest.fixture(autouse=True)
def development(settings: Any) -> None:
    """The test runner turns DEBUG off, which the command reads as production."""
    settings.DEBUG = True


def generate(**changes: Any) -> demo.DemoData:
    return demo.generate(**{**ARGS, **changes})


def rows_of(data: demo.DemoData, entity: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for file in data.files:
        if file.entity == entity:
            parsed = list(csv.reader(io.StringIO(file.content.decode("utf-8-sig"))))
            rows += [dict(zip(HEADERS[entity], row, strict=True)) for row in parsed[1:]]
    return rows


def run(output: Path, *extra: str) -> str:
    out = io.StringIO()
    call_command(
        "generate_demo_data",
        "--seed=1",
        "--end-date=2026-12-20",
        "--skus=6",
        "--weeks=104",
        f"--output={output}",
        *extra,
        stdout=out,
    )
    return out.getvalue()


# ---- the files ----------------------------------------------------------------------------------


def test_the_documented_seed_keeps_its_files() -> None:
    """docs/demo-data.md promises the same files for the same arguments, also in later versions. If
    this fails after a deliberate change, update the hash and say so in the pull request."""
    digest = hashlib.sha256(b"".join(file.content for file in generate().files)).hexdigest()
    assert digest == "cf6ba133b81e153f7ebc56f35e888d665dc895acc2aec4d13699989fa54fc737"


def test_arguments_change_the_data_but_more_skus_keep_the_first_ones() -> None:
    base = generate()
    assert generate(seed=2).files != base.files
    assert generate(skus=9).items[:6] == base.items


@pytest.mark.parametrize(("catalog", "language"), [("food", "es"), ("retail", "en")])
def test_every_row_imports_through_the_api(world: World, catalog: str, language: str) -> None:
    api = client(world.a)
    data = generate(catalog=catalog, language=language)
    before = {entity: count(world.a.tenant, entity) for entity in HEADERS}
    for file in data.files:
        job = checked(api, file.entity, file.content, file.name)
        assert (job["status"], job["invalid_rows"]) == ("ready", 0), job
        committed(api, job["id"])
    for entity in HEADERS:
        added = count(world.a.tenant, entity) - before[entity]
        assert added == len(rows_of(data, entity)) > 0
    with tenant_context(world.a.tenant):
        parts = Purchase.objects.filter(item__sku__startswith=data.items[0].sku[:4])
        assert parts.exists() and not parts.filter(supplier_part=None).exists()


def test_each_archetype_is_there_with_stockouts() -> None:
    for archetype in Archetype:
        items = [i for i in generate().items if i.spec.archetype is archetype]
        assert len(items) == 2
        assert any(item.history.stockouts() for item in items)


@pytest.mark.parametrize("catalog", sorted(demo.CATALOGS))
def test_the_stock_file_gives_back_the_exact_stockouts(catalog: str) -> None:
    data = generate(catalog=catalog)
    stock = rows_of(data, "stock")
    for item in data.items:
        counts = [
            StockCount(
                date.fromisoformat(row["as_of_date"]),
                Decimal(row["on_hand"]),
                row["is_stockout"] == "true",
            )
            for row in stock
            if row["sku"] == item.sku
        ]
        result = derive_sku_stockouts(
            SkuStockHistory(SeriesKey(item.sku, "MAIN"), counts), as_of=ARGS["end_date"]
        )
        assert result.status is Status.OK and result.unknown == ()
        assert tuple((p.start, p.end) for p in result.periods) == item.history.stockouts()


def test_a_long_history_is_split_into_files_that_fit(settings: Any) -> None:
    whole = generate()
    settings.IMPORT_MAX_ROWS = 1000
    split = generate()
    assert [file.name for file in split.files][3:5] == [
        "04-sales-part-1.csv",
        "05-sales-part-2.csv",
    ]
    assert rows_of(split, "sales") == rows_of(whole, "sales")
    assert all(file.content.count(b"\r\n") <= 1001 for file in split.files)


def test_every_product_of_every_catalog_is_valid() -> None:
    for name, catalog in demo.CATALOGS.items():
        size = sum(len(products) for products in catalog.products.values())
        data = generate(catalog=name, skus=size + 3)
        tenant = demo.create_tenant(slug=name, name=name)
        assert demo.load(tenant, data.files)[Entity.ITEMS] == size + 3
        assert data.items[size].name == f"{data.items[0].name} (2)"


# ---- the command --------------------------------------------------------------------------------


def test_files_only(tmp_path: Path) -> None:
    output = tmp_path / "new" / "folder"
    text = run(output)
    data = generate()
    assert {p.name: p.read_bytes() for p in output.iterdir()} == {
        file.name: file.content for file in data.files
    }
    assert "steady: 2 items" in text and "tenant" not in text
    assert not Tenant.objects.exists()


def test_a_loaded_tenant_is_new_audited_and_alone(world: World, tmp_path: Path) -> None:
    others = {entity: count(world.a.tenant, entity) for entity in HEADERS}
    text = run(tmp_path, "--tenant=demo", "--tenant-name=Colmado Demo")
    tenant = Tenant.objects.get(slug="demo")
    assert tenant.name == "Colmado Demo" and f"(id {tenant.pk})" in text
    data = generate()
    for entity in HEADERS:
        assert count(tenant, entity) == len(rows_of(data, entity))
    assert {entity: count(world.a.tenant, entity) for entity in HEADERS} == others
    with tenant_context(tenant):
        assert Location.objects.get().is_default
        assert SupplierPart.objects.filter(is_active=True).count() == 6
        assert StockRecord.objects.filter(is_stockout=True).exists()
        audited: dict[str, int] = {}
        for event in AuditEvent.objects.filter(event_type="demo.rows_created"):
            assert event.actor_id is None
            entity = event.payload["entity"]
            audited[entity] = audited.get(entity, 0) + len(event.payload["rows"])
    assert audited == {entity: len(rows_of(data, entity)) for entity in HEADERS}


def test_production_needs_an_explicit_flag(tmp_path: Path, settings: Any) -> None:
    settings.DEBUG = False
    output = tmp_path / "out"
    for extra in ([], ["--tenant=demo"]):
        with pytest.raises(CommandError, match="--allow-production"):
            run(output, *extra)
    assert not output.exists() and not Tenant.objects.exists()
    run(output, "--tenant=demo", "--allow-production")
    assert Tenant.objects.filter(slug="demo").exists()


def test_an_empty_tenant_waits_for_the_import(tmp_path: Path) -> None:
    text = run(tmp_path, "--tenant=demo", "--empty")
    tenant = Tenant.objects.get(slug="demo")
    assert "no data loaded" in text and len(list(tmp_path.iterdir())) == 6
    assert all(count(tenant, entity) == 0 for entity in HEADERS)
    assert audit_events(tenant, "demo.") == []
    [event] = audit_events(tenant, "location.")
    with tenant_context(tenant):
        assert event.target_id == str(Location.objects.get().pk)
    assert event.event_type == "location.created" and event.payload["after"]["is_default"] is True


def test_data_is_never_loaded_into_a_tenant_that_has_some(world: World) -> None:
    before = {entity: count(world.a.tenant, entity) for entity in HEADERS}
    with pytest.raises(demo.DemoRefused, match="already has data"):
        demo.load(world.a.tenant, generate().files)
    assert {entity: count(world.a.tenant, entity) for entity in HEADERS} == before


def test_creating_the_tenant_is_a_platform_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    real = record_platform_event

    def spy(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(demo, "record_platform_event", spy)
    run(tmp_path, "--tenant=demo", "--empty")
    tenant = Tenant.objects.get(slug="demo")
    assert seen == [{"event_type": "tenant.created", "actor": None, "target": tenant}]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--tenant=taken"], "exists already"),
        (["--tenant=123"], "only digits"),
        (["--tenant=not a slug"], "slug"),
        (["--empty"], "need --tenant"),
        (["--tenant-name=X"], "need --tenant"),
        (["--end-date=2999-01-01"], "future"),
        (["--end-date=20261220"], "invalid"),
        (["--weeks=103"], "weeks"),
        (["--skus=2"], "SKUs"),
        (["--skus=1001"], "SKUs"),
    ],
)
def test_refusals_write_nothing(tmp_path: Path, extra: list[str], message: str) -> None:
    Tenant.objects.create(name="Taken", slug="taken")
    output = tmp_path / "out"
    with pytest.raises(CommandError, match=message):
        run(output, *extra)
    assert not output.exists()
    assert Tenant.objects.count() == 1


def test_a_folder_with_files_is_never_written_to(tmp_path: Path) -> None:
    (tmp_path / "mine.txt").write_text("keep")
    with pytest.raises(CommandError, match="not an empty folder"):
        run(tmp_path, "--tenant=demo")
    assert [p.name for p in tmp_path.iterdir()] == ["mine.txt"]
    assert not Tenant.objects.exists()


def test_a_refused_row_or_a_failed_write_undoes_the_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = demo._part_row
    monkeypatch.setattr(demo, "_part_row", lambda item: [*real(item)[:-2], "1e2", "true"])
    with pytest.raises(demo.DemoRejected, match="03-supplier-parts.csv, row 2, column 'unit_cost'"):
        run(tmp_path / "a", "--tenant=demo")
    assert not Tenant.objects.exists() and not Item.objects.all_tenants().exists()
    monkeypatch.undo()

    def full(self: Path, content: bytes) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(CommandError, match="disk full"):
        run(tmp_path / "b", "--tenant=demo")
    assert not Tenant.objects.exists()
