"""S4-09: the lists show each item's forecast in the last run, the detail its history."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from catalog.models import Item, Location
from django.utils import timezone
from forecasts.models import Forecast, ForecastRun
from forecasts.serializers import ItemForecastSerializer
from forecasts.services import save_forecasts
from support.services import delete_records
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import World
from tests.test_forecasts import CUTOFF, WHY, make_item, run

OVERVIEW = "/api/stock-overview/"


@pytest.fixture
def tenant(world: World) -> Iterator[Tenant]:
    with tenant_context(world.a.tenant):
        yield world.a.tenant


def make_run(world: World, status: str = "succeeded", cutoff: date = CUTOFF) -> ForecastRun:
    now = timezone.now()
    ended = status not in ("queued", "running")
    made: ForecastRun = ForecastRun.objects.create(
        status=status,
        error_code="run_failed" if status == "failed" else "",
        data_cutoff=cutoff,
        review_period_days=7,
        created_by=world.a.users["buyer"],
        created_at=now,
        heartbeat_at=now,
        finished_at=now if ended else None,
    )
    return made


def add(run: ForecastRun, sku: str, **values: Any) -> Forecast:
    """A forecast without numbers for a new item. Tier 0 unless `values` says otherwise."""
    row = {
        "tier": 0,
        "tier_status": "INSUFFICIENT_DATA",
        "tier_reasons": ["BELOW_MINIMUM"],
        "tier_needs": [],
        "status": "INSUFFICIENT_DATA",
    } | values
    item = Item.objects.create(sku=sku, name=sku, stock_unit="unit")
    made: Forecast = Forecast.objects.create(
        run=run,
        item=item,
        location=Location.objects.get(is_default=True),
        data_cutoff=run.data_cutoff,
        **row,
    )
    return made


def get(world: World, path: str = OVERVIEW, **params: Any) -> dict[str, Any]:
    response = World.client_for(world.a.users["viewer"]).get(path, params)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def by_sku(world: World, path: str = OVERVIEW, **params: Any) -> dict[str, Any]:
    return {row["sku"]: row["forecast"] for row in get(world, path, **params)["results"]}


@pytest.mark.parametrize("path", [OVERVIEW, "/api/items/"])
def test_a_list_shows_the_first_week_of_the_forecast(
    world: World, tenant: Tenant, path: str
) -> None:
    item = make_item(tenant)
    (saved,) = save_forecasts([run(tenant, item)], run=make_run(world))
    assert by_sku(world, path, search="RICE")["RICE"] == {
        "id": saved.pk,
        "status": "OK",
        "tier": 1,
        "tier_reasons": ["MEETS_BASELINE"],
        "low_confidence": saved.low_confidence,
        "demoted_from": None,
        "last_data_date": (CUTOFF - timedelta(days=6)).isoformat(),
        "first_period": saved.periods[0],
    }


def test_the_weeks_without_imported_sales_are_not_the_first_week(
    world: World, tenant: Tenant
) -> None:
    outcome = run(tenant, make_item(tenant))
    made = make_run(world)
    (saved,) = save_forecasts([outcome], run=made)
    past = {"week_start": "2026-05-18", "low": "1.000", "median": "2.000", "high": "3.000"}
    shown = Forecast(data_cutoff=saved.data_cutoff, periods=[past, *saved.periods])
    first = ItemForecastSerializer().get_first_period(shown)
    assert first is not None and first == saved.periods[0]
    assert first["week_start"] == get(world, f"/api/forecast-runs/{made.pk}/")["first_week"]


@pytest.mark.parametrize("later", ["queued", "running", "failed"])
def test_only_a_completed_run_is_shown(world: World, tenant: Tenant, later: str) -> None:
    shown = add(make_run(world, "partial"), "OLD")
    unfinished = make_run(world, later)
    Forecast.objects.create(
        run=unfinished,
        item=shown.item,
        location=shown.location,
        data_cutoff=CUTOFF,
        tier=None,
        tier_status="",
        tier_reasons=[],
        tier_needs=[],
        status="FAILED",
    )
    assert by_sku(world)["OLD"]["id"] == shown.pk


def test_an_item_the_last_run_did_not_cover_never_shows_an_older_forecast(
    world: World, tenant: Tenant
) -> None:
    add(make_run(world), "GONE")
    add(make_run(world), "NEW")
    rows = by_sku(world)
    assert rows["GONE"] is None
    assert rows["NEW"]["status"] == "INSUFFICIENT_DATA"


def test_a_forecast_that_support_deleted_is_not_shown(world: World, tenant: Tenant) -> None:
    made = add(make_run(world), "BAD")
    delete_records(tenant_slug=tenant.slug, kind="forecast", ids=[made.pk], apply=True, **WHY)
    assert by_sku(world)["BAD"] is None


def test_filters_by_tier_and_by_what_needs_attention(world: World, tenant: Tenant) -> None:
    Item.objects.update(is_active=False)
    made = make_run(world)
    add(made, "THIN")
    add(made, "STALE", tier_status="STALE", tier_reasons=["MEETS_BASELINE", "STALE_DATA"])
    add(made, "CLASH", tier_reasons=["BELOW_MINIMUM", "STALE_DATA", "INCONSISTENT_STOCK"])
    add(made, "BROKEN", tier=None, tier_status="", tier_reasons=[], status="FAILED")
    save_forecasts([run(tenant, make_item(tenant))], run=made)
    Item.objects.create(sku="LATE", name="LATE", stock_unit="unit")

    def skus(**params: Any) -> list[str]:
        body = get(world, **params)
        assert body["count"] == len(body["results"])
        return [row["sku"] for row in body["results"]]

    assert skus(tier="0") == ["CLASH", "STALE", "THIN"]
    assert skus(tier="1") == ["RICE"]
    assert skus(tier="2") == []
    assert skus(tier="none") == ["BROKEN", "LATE"]
    assert skus(forecast_status="INSUFFICIENT_DATA") == ["CLASH", "STALE", "THIN"]
    assert skus(forecast_status="STALE_DATA") == ["CLASH", "STALE"]
    assert skus(forecast_status="INCONSISTENT_STOCK") == ["CLASH"]
    assert skus(forecast_status="FAILED") == ["BROKEN"]
    assert skus(forecast_status="NOT_EVALUATED") == ["LATE"]
    assert skus(tier="none", forecast_status="FAILED", search="BRO") == ["BROKEN"]
    assert skus(ordering="-tier", tier="1") == ["RICE"]
    assert skus(ordering="tier")[:4] == ["THIN", "STALE", "CLASH", "RICE"]


def test_without_a_run_every_item_is_not_evaluated(world: World, tenant: Tenant) -> None:
    every = get(world)["count"]
    assert every > 0
    assert get(world, tier="none")["count"] == every
    assert get(world, forecast_status="NOT_EVALUATED")["count"] == every
    assert get(world, tier="0")["count"] == 0


@pytest.mark.parametrize("params", [{"tier": "4"}, {"tier": ""}, {"forecast_status": "stale"}])
def test_an_unknown_choice_is_refused(world: World, params: dict[str, str]) -> None:
    response = World.client_for(world.a.users["viewer"]).get(OVERVIEW, params)
    assert (response.status_code, response.json()["code"]) == (400, "invalid_filter")


def test_another_tenants_run_changes_nothing(world: World, tenant: Tenant) -> None:
    shown = add(make_run(world), "MINE")
    with tenant_context(world.b.tenant):
        add(make_run(world), "THEIRS")
    assert by_sku(world)["MINE"]["id"] == shown.pk
    assert "THEIRS" not in by_sku(world)


def test_the_number_of_queries_does_not_grow_with_the_rows(
    world: World, tenant: Tenant, django_assert_max_num_queries: Any
) -> None:
    made = make_run(world)
    for n in range(12):
        add(made, f"Q-{n}")
    with django_assert_max_num_queries(14):
        assert len(by_sku(world, search="Q-")) == 12


def test_the_detail_has_the_weekly_sales_the_model_saw(world: World, tenant: Tenant) -> None:
    item = make_item(tenant)
    (saved,) = save_forecasts([run(tenant, item)], run=make_run(world))
    body = get(world, f"/api/forecasts/{saved.pk}/")
    assert (body["item_sku"], body["item_stock_unit"], body["periods"]) == (
        "RICE",
        "lb",
        saved.periods,
    )
    assert len(body["history"]) == 20
    assert body["history"][0] == {"week_start": "2026-01-05", "sold": "3.125", "state": "observed"}
    assert body["history"][-1]["week_start"] < body["periods"][0]["week_start"]


def test_the_detail_of_an_item_without_a_model_has_no_history(world: World, tenant: Tenant) -> None:
    thin = add(make_run(world), "THIN")
    body = get(world, f"/api/forecasts/{thin.pk}/")
    assert (body["status"], body["history"], body["periods"]) == ("INSUFFICIENT_DATA", [], [])


@pytest.mark.parametrize(
    ("cutoff", "first_week"),
    [(date(2026, 12, 27), "2026-12-28"), (date(2026, 12, 30), "2026-12-28")],
)
def test_a_run_says_its_first_week(
    world: World, tenant: Tenant, cutoff: date, first_week: str
) -> None:
    made = make_run(world, cutoff=cutoff)
    assert get(world, f"/api/forecast-runs/{made.pk}/")["first_week"] == first_week
