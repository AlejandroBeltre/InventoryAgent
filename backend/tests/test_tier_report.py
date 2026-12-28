"""S4-10 (FR-C5): the report counts every active item once and says what would raise its tier.

Reads across tenants are in the production registry (tests/harness/endpoints.py)."""

from __future__ import annotations

import csv
import io
from datetime import date
from typing import Any

import pytest
from catalog.models import Item, Location
from django.urls import reverse
from django.utils import timezone, translation
from forecasts.messages import NEED_LABELS, NEED_MESSAGES, TIER_NAMES, TIER_STATUS_NAMES
from forecasts.models import Forecast, ForecastRun
from forecasts.runs import latest_completed_run
from tenants.context import tenant_context
from tenants.models import Tenant

from engine.tiers import NeedCode, Tier, TierStatus
from tests.harness.world import World
from tests.test_forecast_runs import make_item, start

CUTOFF = date(2026, 1, 4)
FIELDS = {
    NeedCode.HISTORY_WEEKS: (30, 52),
    NeedCode.VERIFIED_STOCK_WEEKS: (0, 52),
    NeedCode.RECENT_DATA: (None, None),
}


@pytest.fixture
def tenant(world: World) -> Tenant:
    """Tenant A without its sample item."""
    with tenant_context(world.a.tenant):
        Item.objects.update(is_active=False)
    return world.a.tenant


def make_run(world: World, status: str = "succeeded") -> ForecastRun:
    now = timezone.now()
    ended = status not in ("queued", "running")
    with tenant_context(world.a.tenant):
        run: ForecastRun = ForecastRun.objects.create(
            status=status,
            error_code="run_failed" if status == "failed" else "",
            data_cutoff=CUTOFF,
            review_period_days=7,
            created_by=world.a.users["buyer"],
            created_at=now,
            heartbeat_at=now,
            finished_at=now if ended else None,
        )
    return run


def add(
    run: ForecastRun, sku: str, tier: int | None, *needs: NeedCode, name: str = "", **changes: Any
) -> Item:
    """An active item with the outcome that the run stored for it."""
    with tenant_context(run.tenant):
        item: Item = Item.objects.create(sku=sku, name=name or f"Item {sku}", stock_unit="unit")
        values: dict[str, Any] = {
            "tier": tier,
            "tier_status": "OK",
            "status": "OK",
            "tier_needs": [
                {"code": code.value, "have": FIELDS[code][0], "required": FIELDS[code][1]}
                for code in needs
            ],
            "last_data_date": CUTOFF,
        }
        if tier is None:
            values |= {"tier_status": "", "status": "FAILED", "last_data_date": None}
        elif tier == 0:
            values |= {"tier_status": "INSUFFICIENT_DATA", "status": "INSUFFICIENT_DATA"}
        else:
            values |= {
                "model_name": "naive",
                "horizon_weeks": 1,
                "low_level": 0.1,
                "high_level": 0.9,
                "periods": [{"week_start": "2026-01-05", "low": "1", "median": "2", "high": "3"}],
            }
        Forecast.objects.create(
            run=run,
            item=item,
            location=Location.objects.get(is_default=True),
            data_cutoff=run.data_cutoff,
            tier_reasons=[],
            **values | changes,
        )
    return item


def get(world: World, name: str, run: ForecastRun | None = None, **options: Any) -> Any:
    api = World.client_for(world.a.users["viewer"])
    args = [run.pk] if run else []
    return api.get(reverse(f"forecasts:{name}", args=args), options.pop("params", {}), **options)


def rows(response: Any) -> list[list[str]]:
    assert response.status_code == 200, response.content
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))


def test_the_counts_add_up_to_the_active_items(world: World, tenant: Tenant) -> None:
    run = make_run(world, "partial")
    add(run, "A", 0, NeedCode.HISTORY_WEEKS)
    add(run, "B", 1, NeedCode.HISTORY_WEEKS, NeedCode.VERIFIED_STOCK_WEEKS)
    add(run, "C", 1, NeedCode.VERIFIED_STOCK_WEEKS, NeedCode.HISTORY_WEEKS)
    add(run, "D", 1, NeedCode.RECENT_DATA)
    add(run, "E", 3)
    add(run, "F", None)
    gone = add(run, "G", 2, NeedCode.HISTORY_WEEKS)
    with tenant_context(tenant):
        Item.objects.filter(pk=gone.pk).update(is_active=False)
        Item.objects.create(sku="NEW", name="Added after the run", stock_unit="unit")

    report = get(world, "forecastrun-tier-report", run).json()
    assert report == {
        "run": run.pk,
        "data_cutoff": "2026-01-04",
        "total_items": 7,
        "tiers": [
            {"tier": 0, "name": "Manual", "items": 1},
            {"tier": 1, "name": "Baseline", "items": 3},
            {"tier": 2, "name": "Calibrated", "items": 0},
            {"tier": 3, "name": "Seasonal", "items": 1},
        ],
        "failed_items": 1,
        "not_covered_items": 1,
        "needs": [
            {"code": "HISTORY_WEEKS", "label": "Longer sales history", "items": 3},
            {"code": "VERIFIED_STOCK_WEEKS", "label": "Weeks with known stock", "items": 2},
            {"code": "RECENT_DATA", "label": "Recent sales or stock records", "items": 1},
        ],
    }
    assert len(rows(get(world, "forecastrun-tier-report-csv", run))) == 1 + report["total_items"]


def test_the_file_has_one_row_per_item_with_what_it_lacks(world: World, tenant: Tenant) -> None:
    run = make_run(world)
    add(run, "D", 3)
    add(run, "C", None)
    add(run, "B", 1, NeedCode.RECENT_DATA, tier_status="STALE", demoted_from=2)
    add(run, "A", 0, NeedCode.HISTORY_WEEKS, NeedCode.VERIFIED_STOCK_WEEKS, name="=1+1")
    with tenant_context(tenant):
        Item.objects.create(sku="E", name="New", stock_unit="unit")
    response = get(world, "forecastrun-tier-report-csv", run, HTTP_ACCEPT="text/csv")
    assert response["Content-Type"] == "text/csv"
    assert response["Content-Disposition"] == 'attachment; filename="tier-report-2026-01-04.csv"'
    assert rows(response) == [
        [
            "SKU",
            "Name",
            "Tier",
            "Tier name",
            "Data status",
            "Moved down from tier",
            "Last sale or stock record",
            "What would raise the tier",
        ],
        [
            "A",
            "'=1+1",
            "0",
            "Manual",
            "Insufficient data",
            "",
            "2026-01-04",
            "Weeks from the first sale to the latest sale or stock record: 30 of 52. "
            "Weeks with known stock, from stock counts: 0 of 52.",
        ],
        [
            "B",
            "Item B",
            "1",
            "Baseline",
            "Stale data",
            "2",
            "2026-01-04",
            "Add recent sales or stock records. The latest ones are too old.",
        ],
        ["C", "Item C", "", "", "The forecast of this item failed with an error.", "", "", ""],
        [
            "D",
            "Item D",
            "3",
            "Seasonal",
            "OK",
            "",
            "2026-01-04",
            "Nothing. This is the highest tier.",
        ],
        ["E", "New", "", "", "Not in this forecast run", "", "", "Run the forecast again."],
    ]


def test_the_report_is_in_the_callers_language(world: World, tenant: Tenant) -> None:
    run = make_run(world)
    add(run, "A", 0, NeedCode.VERIFIED_STOCK_WEEKS)
    spanish: dict[str, Any] = {"HTTP_ACCEPT_LANGUAGE": "es"}
    report = get(world, "forecastrun-tier-report", run, **spanish).json()
    assert [tier["name"] for tier in report["tiers"]] == [
        "Manual",
        "Base",
        "Calibrado",
        "Estacional",
    ]
    assert report["needs"][0]["label"] == "Semanas con existencias conocidas"
    header, row = rows(get(world, "forecastrun-tier-report-csv", run, **spanish))
    sentence = "Semanas con existencias conocidas por recuentos: 0 de 52."
    assert (header[-1], row[-1]) == ("Qué subiría el nivel", sentence)
    (listed,) = get(world, "forecast-list", **spanish).json()["results"]
    assert listed["tier_needs"][0]["message"] == sentence


def test_every_code_of_the_gate_has_its_text() -> None:
    assert set(NEED_LABELS) == set(NEED_MESSAGES) == set(NeedCode)
    assert set(TIER_NAMES) == set(Tier)
    assert set(TIER_STATUS_NAMES) == set(TierStatus)
    with translation.override("es"):
        for text in [*NEED_LABELS.values(), *NEED_MESSAGES.values()]:
            with translation.override("en"):
                english = str(text)
            assert str(text) != english


@pytest.mark.parametrize("status", ["queued", "running", "failed"])
def test_a_run_that_did_not_complete_has_no_report(
    world: World, tenant: Tenant, status: str
) -> None:
    run = make_run(world, status)
    for name, accept in (("tier-report", "application/json"), ("tier-report-csv", "text/csv")):
        response = get(world, f"forecastrun-{name}", run, HTTP_ACCEPT=accept)
        assert response.status_code == 409
        assert response.json()["code"] == "forecast_run_not_completed"


def test_the_latest_completed_run_is_not_a_failed_or_working_one(
    world: World, tenant: Tenant
) -> None:
    def completed(value: str) -> list[int]:
        response = get(world, "forecastrun-list", params={"completed": value})
        return [run["id"] for run in response.json()["results"]]

    failed = make_run(world, "failed")
    with tenant_context(tenant):
        assert latest_completed_run() is None
    assert completed("true") == []
    old, latest = make_run(world), make_run(world, "partial")
    working = make_run(world, "running")
    with tenant_context(tenant):
        assert latest_completed_run() == latest
    with tenant_context(world.b.tenant):
        assert latest_completed_run() is None
    assert completed("true") == [latest.pk, old.pk]
    assert completed("false") == [working.pk, failed.pk]
    assert get(world, "forecastrun-list", params={"completed": "yes"}).status_code == 400


def test_the_forecasts_filter_by_tier(world: World, tenant: Tenant) -> None:
    run = make_run(world)
    add(run, "A", 0)
    add(run, "B", 1)
    response = get(world, "forecast-list", params={"tier": "1"})
    assert [row["item_sku"] for row in response.json()["results"]] == ["B"]
    assert get(world, "forecast-list", params={"tier": "4"}).status_code == 400


def test_the_queries_do_not_grow_with_the_items(
    world: World, tenant: Tenant, django_assert_max_num_queries: Any
) -> None:
    run = make_run(world)
    for number in range(30):
        add(run, f"S{number}", 0, NeedCode.HISTORY_WEEKS)
    for name in ("forecastrun-tier-report", "forecastrun-tier-report-csv"):
        with django_assert_max_num_queries(12):
            assert get(world, name, run).status_code == 200


def test_the_report_of_a_real_run(world: World, tenant: Tenant) -> None:
    make_item(tenant, "STEADY")
    make_item(tenant, "NO-SUPPLIER", lead_time=None)
    assert start(world).status_code == 202
    with tenant_context(tenant):
        run = latest_completed_run()
    assert run is not None
    report = get(world, "forecastrun-tier-report", run).json()
    assert [tier["items"] for tier in report["tiers"]] == [1, 1, 0, 0]
    missing = {need["code"]: need["items"] for need in report["needs"]}
    assert missing["SUPPLIER_LEAD_TIME"] == missing["HISTORY_WEEKS"] == 1
    _header, no_supplier, steady = rows(get(world, "forecastrun-tier-report-csv", run))
    assert no_supplier[-1] == "Add an active supplier part with its lead time."
    assert steady[2:5] == ["1", "Baseline", "OK"]
    assert "Weeks with known stock, from stock counts: 20 of 52." in steady[-1]
