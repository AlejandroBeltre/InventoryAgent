"""S3-08: backtests are stored per item with every model, read back exactly and never change."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from audit.models import AuditEvent
from catalog.models import Item
from catalog.services import ensure_default_location
from django.db import DatabaseError, IntegrityError, transaction
from forecasts import backtests
from forecasts.backtests import save_backtests, stored_backtest
from forecasts.models import Backtest
from forecasts.services import series_key
from support.services import SupportRefused, delete_records, restore_records
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing, TenantMismatch
from tenants.forecasters import create_forecaster
from tenants.models import Tenant

from engine.backtest import BacktestConfig, BacktestResult, BacktestStatus, backtest
from engine.forecasting import ForecastRequest, QuantileLevels, load_request
from engine.stockouts import Status
from engine.weekly import WeekBucket, WeeklySeries, WeekState
from tests.harness.world import World

START = date(2025, 1, 6)  # a Monday
LEVELS = QuantileLevels(0.05, 0.975)
CONFIG = BacktestConfig(max_origins=4, step_weeks=3)
WHY = {"reason": "Client asked to remove a test row", "ticket": "SUP-1", "operator": "Dana Support"}


@pytest.fixture
def tenant(world: World) -> Tenant:
    return world.a.tenant


def make_request(tenant: Tenant, sku: str = "RICE", weeks: int = 60) -> ForecastRequest:
    """A new item with a weekly series. Call inside the tenant's context."""
    item = Item.objects.create(sku=sku, name=sku, stock_unit="lb")
    buckets = tuple(
        WeekBucket(
            START + timedelta(days=7 * i),
            Decimal(f"{3 + i * i % 5}.125"),
            WeekState.STOCKOUT if i % 17 == 16 else WeekState.OBSERVED,
        )
        for i in range(weeks)
    )
    series = WeeklySeries(
        series_key(item.pk, ensure_default_location(tenant).pk),
        Status.OK,
        Status.OK,
        START + timedelta(days=7 * weeks - 1),
        buckets,
    )
    return ForecastRequest(series, 3, LEVELS)


def run(tenant: Tenant, *requests: ForecastRequest) -> tuple[BacktestResult, ...]:
    models = [create_forecaster(tenant, name) for name in ("naive", "seasonal_naive", "tsb")]
    return backtest(requests, models, config=CONFIG)


def make_row(tenant: Tenant, sku: str = "RICE", weeks: int = 60) -> Backtest:
    request = make_request(tenant, sku, weeks)
    return save_backtests([request], run(tenant, request))[0]


def reloaded(row: Backtest) -> Backtest:
    found: Backtest = Backtest.objects.get(pk=row.pk)
    return found


def test_a_backtest_is_stored_with_every_model_and_read_back_exactly(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        request = make_request(tenant)
        (result,) = run(tenant, request)
        # seasonal_naive needs 54 observed weeks, so it misses some origins. That is stored too.
        assert {m.status for m in result.models} == {BacktestStatus.OK, BacktestStatus.PARTIAL}
        assert any(m.missed for m in result.models)
        (saved,) = save_backtests([request], [result], actor=world.a.users["admin"])
        row = reloaded(saved)
        assert stored_backtest(row) == result
        assert (row.status, row.horizon_weeks, len(row.origins)) == ("OK", 3, 4)
        assert [m["name"] for m in row.results] == [
            "naive_baseline",
            "naive",
            "seasonal_naive",
            "tsb",
        ]
        assert isinstance(row.results[0]["accuracy"]["pinball"], str)
        event = AuditEvent.objects.get(event_type="backtest.created")
        assert event.actor == world.a.users["admin"]
        assert event.payload == {"count": 1, "statuses": {"OK": 1}, "ids": [row.pk]}


def test_a_stored_backtest_can_be_run_again(tenant: Tenant) -> None:
    with tenant_context(tenant):
        row = reloaded(make_row(tenant))
        stored = stored_backtest(row)
        request = load_request(
            row.inputs,
            key=stored.key,
            data_cutoff=stored.data_cutoff,
            horizon_weeks=stored.horizon_weeks,
            levels=stored.levels,
        )
        models = [create_forecaster(tenant, m.name, **m.parameters) for m in stored.models[1:]]
        assert backtest([request], models, config=stored.config) == (stored,)


def test_too_little_history_is_on_record_without_numbers(tenant: Tenant) -> None:
    with tenant_context(tenant):
        row = reloaded(make_row(tenant, weeks=20))
        assert (row.status, row.results, row.origins, row.scale) == (
            "INSUFFICIENT_DATA",
            [],
            [],
            None,
        )
        assert "usable origin" in row.message
        assert stored_backtest(row).status is BacktestStatus.INSUFFICIENT_DATA


def test_a_result_of_another_request_is_refused(tenant: Tenant) -> None:
    with tenant_context(tenant):
        request, other = make_request(tenant), make_request(tenant, "BEANS")
        (result,) = run(tenant, request)
        wrong: list[tuple[list[ForecastRequest], BacktestResult]] = [
            ([other], result),
            ([replace(request, horizon_weeks=2)], result),
            ([request], replace(result, data_cutoff=START)),
            ([request], replace(result, levels=QuantileLevels())),
            ([request, other], result),
        ]
        for requests, answer in wrong:
            with pytest.raises(ValueError):
                save_backtests(requests, [answer])
        assert not Backtest.objects.exists()


def test_all_or_nothing_in_the_order_given(tenant: Tenant, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backtests, "BATCH", 2)
    with tenant_context(tenant):
        requests = [make_request(tenant, f"S{i}") for i in range(3)][::-1]
        results = run(tenant, *requests)
        rows = save_backtests(requests, results)
        assert [str(row.item_id) for row in rows] == [r.series.key.item for r in requests]
        events = AuditEvent.objects.filter(event_type="backtest.created")
        assert sorted(e.payload["count"] for e in events) == [1, 2]

        nowhere = series_key(10**9, rows[0].location_id)
        bad = replace(requests[0], series=replace(requests[0].series, key=nowhere))
        with pytest.raises(TenantMismatch):
            save_backtests([*requests, bad], [*results, replace(results[0], key=nowhere)])
        assert Backtest.objects.count() == 3 and events.count() == 2
        assert save_backtests([], []) == []


def test_backtests_stay_inside_their_tenant(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        request = make_request(tenant)
        results = run(tenant, request)
        (row,) = save_backtests([request], results)
    with tenant_context(world.b.tenant):
        assert not Backtest.objects.filter(pk=row.pk).exists()
        with pytest.raises(TenantMismatch):
            save_backtests([request], results)
        assert Backtest.objects.count() == 0
    with pytest.raises(TenantContextMissing):
        save_backtests([request], results)


def test_a_stored_backtest_never_changes(tenant: Tenant) -> None:
    with tenant_context(tenant):
        row = make_row(tenant)
        changes: dict[str, Any] = {"results": [{}], "scale": 1, "config": {}, "inputs": {}}
        changes |= {"data_cutoff": START, "message": "x", "origins": ["2025-01-01"]}
        for name, value in changes.items():
            with pytest.raises(DatabaseError, match="never change"), transaction.atomic():
                Backtest.objects.filter(pk=row.pk).update(**{name: value})


@pytest.mark.parametrize(
    ("weeks", "change"),
    [
        (60, {"status": "INSUFFICIENT_DATA"}),
        (60, {"status": "PARTIAL"}),
        (60, {"results": []}),
        (60, {"origins": []}),
        (20, {"status": "OK"}),
        (20, {"scale": 1}),
    ],
)
def test_the_database_refuses_a_row_that_contradicts_itself(
    tenant: Tenant, weeks: int, change: dict[str, Any]
) -> None:
    with tenant_context(tenant):
        request = make_request(tenant, weeks=weeks)
        row = backtests._row(request, run(tenant, request)[0])
        for name, value in change.items():
            setattr(row, name, value)
        with pytest.raises(IntegrityError), transaction.atomic():
            row.save()


def test_support_deletes_the_backtests_before_the_item(tenant: Tenant) -> None:
    with tenant_context(tenant):
        row = make_row(tenant)
        item_id = row.item_id
    args: dict[str, Any] = {"tenant_slug": tenant.slug, "apply": True, **WHY}
    with pytest.raises(SupportRefused, match="1 backtest"):
        delete_records(kind="item", ids=[item_id], **args)
    report = delete_records(kind="backtest", ids=[row.pk], **args)
    assert not {"inputs", "results"} & set(report.records[0].values)
    with tenant_context(tenant):
        assert not Backtest.objects.exists()
    restore_records(kind="backtest", ids=[row.pk], **args)
    with tenant_context(tenant):
        assert Backtest.objects.get() == row
