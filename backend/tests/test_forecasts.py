"""S3-06: forecasts are stored with everything that made them, never change and can be remade."""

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
from forecasts import services
from forecasts.models import Forecast
from forecasts.services import (
    ForecastOutcome,
    reproduce,
    save_forecasts,
    series_key,
    stored_result,
)
from history.models import Sale, StockRecord
from support.services import SupportRefused, delete_records, restore_records
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing, TenantMismatch
from tenants.forecasters import ModelNotEnabledError
from tenants.models import Tenant

from engine.forecasting import (
    ForecastRequest,
    ForecastStatus,
    QuantileLevels,
    SeriesFailure,
    UnknownModelError,
    registry,
)
from engine.stockouts import SkuStockHistory, StockCount
from engine.tiers import Tier, TierStatus, assign_tier
from engine.weekly import PlanningHorizon, SaleEntry, SkuHistory, build_weekly_series
from tests.harness.world import World

START = date(2026, 1, 5)  # a Monday
WEEKS = 20
CUTOFF = START + timedelta(days=7 * WEEKS - 1)
HORIZON = PlanningHorizon(lead_time_days=14, review_period_days=7)
LEVELS = QuantileLevels(0.05, 0.975)
WHY = {"reason": "Client asked to remove a test row", "ticket": "SUP-1", "operator": "Dana Support"}


@pytest.fixture
def tenant(world: World) -> Tenant:
    return world.a.tenant


def make_item(tenant: Tenant, sku: str = "RICE", *, weeks: int = WEEKS) -> Item:
    """An item with a sale and a count in each week. Call inside the tenant's context."""
    item: Item = Item.objects.create(sku=sku, name=sku, stock_unit="lb")
    at = {"item": item, "location": ensure_default_location(tenant)}
    for i in range(weeks):
        day = START + timedelta(days=7 * i)
        Sale.objects.create(date=day, quantity=f"{3 + i % 4}.125", **at)
        StockRecord.objects.create(as_of_date=day, on_hand=20, **at)
    return item


def run(tenant: Tenant, item: Item, cutoff: date = CUTOFF, **changed: Any) -> ForecastOutcome:
    """The engine on the records as they are now. The real run job is S3-07."""
    where = {"item": item, "location": ensure_default_location(tenant)}
    key = series_key(item.pk, where["location"].pk)
    counts = [StockCount(c.as_of_date, c.on_hand) for c in StockRecord.objects.filter(**where)]
    sales = [SaleEntry(s.date, s.quantity) for s in Sale.objects.filter(**where)]
    history = SkuHistory(SkuStockHistory(key, counts, **changed), sales)
    series = build_weekly_series(history, as_of=cutoff)
    tier = assign_tier(history, series, purchases=[], horizon=HORIZON)
    if not tier.can_forecast:
        return ForecastOutcome(tier)
    request = ForecastRequest(series, HORIZON.weeks, LEVELS)
    (result,) = registry.create("naive_baseline").forecast([request])
    return ForecastOutcome(tier, request, result)


def reloaded(row: Forecast) -> Forecast:
    found: Forecast = Forecast.objects.get(pk=row.pk)
    return found


def test_a_forecast_is_stored_with_everything_that_made_it(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        item = make_item(tenant)
        outcome = run(tenant, item)
        (saved,) = save_forecasts([outcome], actor=world.a.users["admin"])
        row = reloaded(saved)
        assert (row.item, row.data_cutoff, row.status) == (item, CUTOFF, "OK")
        assert (row.model_name, row.parameters) == ("naive_baseline", {})
        assert {"python", "inventory-engine"} <= set(row.library_versions)
        assert (row.horizon_weeks, row.low_level, row.high_level) == (3, 0.05, 0.975)
        assert (row.tier, row.tier_status) == (Tier.BASELINE, "OK")
        assert row.tier_reasons == ["MEETS_BASELINE"]
        assert {"code": "HISTORY_WEEKS", "have": 20, "required": 52} in row.tier_needs
        assert (row.demoted_from, row.last_data_date) == (None, CUTOFF - timedelta(days=6))
        assert stored_result(row) == outcome.result
        assert len(row.periods) == 3
        assert row.periods[0]["week_start"] == "2026-05-25"
        assert row.periods[0]["median"] == "6.125"
        event = AuditEvent.objects.get(event_type="forecast.created")
        assert event.actor == world.a.users["admin"]
        assert event.payload == {"count": 1, "statuses": {"OK": 1}, "ids": [row.pk]}


def test_the_same_cutoff_gives_the_same_forecast_and_survives_corrected_records(
    tenant: Tenant,
) -> None:
    with tenant_context(tenant):
        item = make_item(tenant)
        first, again = (save_forecasts([run(tenant, item)])[0] for _ in range(2))
        assert first.pk != again.pk
        assert stored_result(reloaded(first)) == stored_result(reloaded(again))
        assert first.inputs == again.inputs

        # A record after the cutoff changes nothing. One before it changes what a new run sees.
        at = {"item": item, "location_id": first.location_id}
        Sale.objects.create(date=CUTOFF + timedelta(days=1), quantity=99, **at)
        assert run(tenant, item).result == stored_result(reloaded(first))
        Sale.objects.create(date=CUTOFF, quantity=50, **at)
        assert run(tenant, item).result != stored_result(reloaded(first))

        remade = reproduce(reloaded(first))
        assert remade.matches and remade.changed_libraries == ()
        assert remade.largest_difference == 0
        assert remade.result == stored_result(first)


def test_a_reproduction_that_differs_says_so(
    tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tenant_context(tenant):
        outcome = run(tenant, make_item(tenant))
        assert outcome.result is not None
        old = {**outcome.result.library_versions, "python": "2.7", "gone": "1"}
        (row,) = save_forecasts(
            [replace(outcome, result=replace(outcome.result, library_versions=old))]
        )
        assert reproduce(row).matches
        assert reproduce(row).changed_libraries == ("gone", "python")

        class Broken(type(registry.create("naive_baseline"))):  # type: ignore[misc]
            def _predict(self, requests: Any) -> Any:
                return [SeriesFailure("no") for _ in requests]

        monkeypatch.setattr(registry, "create", lambda name, **parameters: Broken())
        remade = reproduce(row)
        assert not remade.matches and remade.result.status is ForecastStatus.FAILED
        assert remade.largest_difference is None
        monkeypatch.undo()

        first, *others = outcome.result.periods
        moved = (replace(first, high=first.high + Decimal("0.001")), *others)
        (close,) = save_forecasts([replace(outcome, result=replace(outcome.result, periods=moved))])
        assert not reproduce(close).matches
        assert reproduce(close).largest_difference == Decimal("0.001")

        (unknown,) = save_forecasts([replace(outcome, result=replace(outcome.result, model="x"))])
        with pytest.raises(UnknownModelError):
            reproduce(unknown)
        switched_off = replace(outcome.result, model="chronos2")
        (refused,) = save_forecasts([replace(outcome, result=switched_off)])
        with pytest.raises(ModelNotEnabledError):
            reproduce(refused)


def test_the_warnings_of_the_tier_gate_are_stored_with_the_forecast(tenant: Tenant) -> None:
    with tenant_context(tenant):
        item = make_item(tenant)
        outcome = run(tenant, item)
        contradicting = replace(outcome.tier, status=TierStatus.INCONSISTENT_STOCK)
        stale = replace(outcome.tier, status=TierStatus.STALE, demoted_from=Tier.CALIBRATED)
        rows = save_forecasts([replace(outcome, tier=gate) for gate in (contradicting, stale)])
        first, second = map(reloaded, rows)
        assert (first.status, first.tier_status) == ("OK", "INCONSISTENT_STOCK")
        assert (second.tier_status, second.demoted_from) == ("STALE", Tier.CALIBRATED)


def test_an_item_at_tier_0_is_on_record_without_a_forecast(tenant: Tenant) -> None:
    with tenant_context(tenant):
        short = run(tenant, make_item(tenant, "SHORT", weeks=3), START + timedelta(days=20))
        late = run(tenant, make_item(tenant, "STALE"), CUTOFF + timedelta(days=60))
        rows = [reloaded(row) for row in save_forecasts([short, late])]
        assert [r.tier for r in rows] == [0, 0]
        assert [r.status for r in rows] == ["INSUFFICIENT_DATA"] * 2
        assert [r.tier_status for r in rows] == ["INSUFFICIENT_DATA", "STALE"]
        assert [r.demoted_from for r in rows] == [None, Tier.BASELINE]
        assert all(r.periods == [] and r.model_name == "" and r.inputs == {} for r in rows)
        with pytest.raises(ValueError, match="allows no forecast"):
            reproduce(rows[0])


def test_a_failed_model_is_stored_with_its_message(tenant: Tenant) -> None:
    with tenant_context(tenant):
        outcome = run(tenant, make_item(tenant))
        assert outcome.result is not None
        result = replace(
            outcome.result, status=ForecastStatus.FAILED, periods=(), message="did not converge"
        )
        (row,) = save_forecasts([replace(outcome, result=result)])
        row = reloaded(row)
        assert (row.status, row.message, row.periods) == ("FAILED", "did not converge", [])


def test_parts_that_do_not_belong_together_are_refused(tenant: Tenant) -> None:
    with tenant_context(tenant):
        ok = run(tenant, make_item(tenant))
        other = run(tenant, make_item(tenant, "BEANS"))
        manual = run(tenant, make_item(tenant, "SHORT", weeks=3), START + timedelta(days=20))
    request, result = ok.request, ok.result
    assert request is not None and result is not None
    wrong: list[tuple[Any, Any, Any]] = [
        (ok.tier, None, None),
        (ok.tier, request, None),
        (manual.tier, request, result),
        (manual.tier, None, result),
        (other.tier, request, result),
        (ok.tier, other.request, result),
        (ok.tier, request, replace(result, data_cutoff=START)),
        (ok.tier, request, replace(result, levels=QuantileLevels())),
        (ok.tier, request, replace(result, periods=result.periods[:-1])),
        (ok.tier, request, replace(result, status=ForecastStatus.FAILED)),
    ]
    for tier, a_request, a_result in wrong:
        with pytest.raises(ValueError):
            ForecastOutcome(tier, a_request, a_result)


def test_all_or_nothing_in_the_order_given(tenant: Tenant, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "BATCH", 2)
    with tenant_context(tenant):
        items = [make_item(tenant, f"S{i}", weeks=12) for i in range(3)]
        outcomes = [run(tenant, item, START + timedelta(days=83)) for item in reversed(items)]
        rows = save_forecasts(outcomes)
        assert [row.item_id for row in rows] == [item.pk for item in reversed(items)]
        events = AuditEvent.objects.filter(event_type="forecast.created")
        assert sorted(pk for e in events for pk in e.payload["ids"]) == sorted(r.pk for r in rows)
        assert sorted(e.payload["count"] for e in events) == [1, 2]

        missing = replace(outcomes[0].tier, key=series_key(10**9, rows[0].location_id))
        bad = ForecastOutcome(replace(missing, tier=Tier.MANUAL))
        with pytest.raises(TenantMismatch):
            save_forecasts([*outcomes, bad])
        assert Forecast.objects.count() == 3 and events.count() == 2
        assert save_forecasts([]) == []


def test_forecasts_stay_inside_their_tenant(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        outcome = run(tenant, make_item(tenant))
        (row,) = save_forecasts([outcome])
    with tenant_context(world.b.tenant):
        assert not Forecast.objects.filter(pk=row.pk).exists()
        with pytest.raises(TenantMismatch):  # the item of tenant A
            save_forecasts([outcome])
        own = make_item(world.b.tenant)
        gate = replace(run(world.b.tenant, own).tier, tier=Tier.MANUAL)
        foreign_place = replace(gate, key=series_key(own.pk, row.location_id))
        with pytest.raises(TenantMismatch):
            save_forecasts([ForecastOutcome(foreign_place)])
        assert Forecast.objects.count() == 0
    with pytest.raises(TenantContextMissing):
        save_forecasts([outcome])


def test_a_stored_forecast_never_changes(tenant: Tenant) -> None:
    with tenant_context(tenant):
        (row,) = save_forecasts([run(tenant, make_item(tenant))])
        other = make_item(tenant, "OTHER", weeks=1)
        changes: dict[str, Any] = {"item_id": other.pk, "tier": 2, "data_cutoff": START}
        changes |= {"periods": [{"low": "9"}], "inputs": {}, "message": "x", "low_level": 0.2}
        changes |= {"model_name": "x", "created_at": "2020-01-01T00:00Z"}
        for name, value in changes.items():
            with pytest.raises(DatabaseError, match="never change"), transaction.atomic():
                Forecast.objects.filter(pk=row.pk).update(**{name: value})
        row.message = "edited"
        with pytest.raises(DatabaseError, match="never change"), transaction.atomic():
            row.save()


@pytest.mark.parametrize(
    "change",
    [
        {"tier": 0},
        {"tier": 4},
        {"model_name": ""},
        {"horizon_weeks": None},
        {"horizon_weeks": 0},
        {"low_level": None},
        {"periods": []},
        {"status": "FAILED"},
        {"status": "ok"},
        {"tier_status": "FINE"},
    ],
)
def test_the_database_refuses_a_row_that_contradicts_itself(
    tenant: Tenant, change: dict[str, Any]
) -> None:
    with tenant_context(tenant):
        row = services._row(run(tenant, make_item(tenant)))
        for name, value in change.items():
            setattr(row, name, value)
        with pytest.raises(IntegrityError), transaction.atomic():
            row.save()


def test_support_deletes_the_forecasts_before_the_item(tenant: Tenant) -> None:
    with tenant_context(tenant):
        item: Item = Item.objects.create(sku="GONE", name="x", stock_unit="unit")
        gate = replace(
            run(tenant, make_item(tenant)).tier,
            key=series_key(item.pk, ensure_default_location(tenant).pk),
            tier=Tier.MANUAL,
        )
        (row,) = save_forecasts([ForecastOutcome(gate)])
        # A long series does not fit in an audit event; the row keeps it.
        (big,) = save_forecasts([run(tenant, Item.objects.get(sku="RICE"))])
    args: dict[str, Any] = {"tenant_slug": tenant.slug, "apply": True, **WHY}
    with pytest.raises(SupportRefused, match="1 forecast"):
        delete_records(kind="item", ids=[item.pk], **args)
    report = delete_records(kind="forecast", ids=[row.pk, big.pk], **args)
    assert all("inputs" not in record.values for record in report.records)
    delete_records(kind="item", ids=[item.pk], **args)
    with pytest.raises(SupportRefused, match="Restore first"):
        restore_records(kind="forecast", ids=[row.pk], **args)
    restore_records(kind="forecast", ids=[big.pk], **args)
    with tenant_context(tenant):
        assert list(Forecast.objects.all()) == [big]
