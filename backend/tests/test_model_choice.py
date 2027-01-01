"""S4-01 (FR-C3, AC-6): a run chooses the model of each item by backtest from tier 2 on, stores why
and with what error, and marks the others as low confidence."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from catalog.models import Item, Location, Supplier
from django.db import IntegrityError, transaction
from forecasts import batches
from forecasts.backtests import stored_backtest
from forecasts.models import Backtest, Forecast
from forecasts.services import ForecastOutcome, reproduce
from history.models import Purchase, StockoutPeriod
from support.services import SupportRefused, delete_records, restore_records
from tenants.context import tenant_context
from tenants.forecasters import switched_on_models
from tenants.models import Tenant

from engine.backtest import BacktestStatus
from engine.forecasting import ForecastStatus, Quantiles, registry
from engine.forecasting.models import chronos2
from engine.selection import CANDIDATES, SEASONAL_CANDIDATES, ChoiceReason, ModelChoice
from engine.tiers import Tier, TierResult, TierStatus
from tests.dates import last_full_day
from tests.harness.world import World
from tests.test_backtests import make_request
from tests.test_forecast_runs import (
    PRIVATE,
    break_model,
    counts,
    make_item,
    outcomes,
    start,
)
from tests.test_forecast_runs import tenant as tenant

WHY = {"reason": "Client asked to remove a test row", "ticket": "SUP-1", "operator": "Dana Support"}


def make_calibrated(tenant: Tenant, sku: str, **options: Any) -> Item:
    """An item that reaches tier 2: over a year of sales, counts and purchases."""
    item = make_item(tenant, sku, **{"weeks": 70, **options})
    with tenant_context(tenant):
        day = last_full_day() - timedelta(days=400)
        Purchase.objects.create(
            item=item,
            location=Location.objects.get(is_default=True),
            supplier=Supplier.objects.get(name="Main"),
            ordered_date=day,
            received_date=day + timedelta(days=7),
            quantity=1,
            unit_cost=1,
        )
    return item


def test_the_choice_is_stored_with_its_error_and_the_backtest(world: World, tenant: Tenant) -> None:
    make_calibrated(tenant, "YEAR")
    make_item(tenant, "YOUNG")
    make_item(tenant, "NEW", weeks=3)
    run = start(world).json()
    assert (run["status"], counts(run)) == ("succeeded", (3, 2, 1, 0))
    rows = outcomes(world, run)

    year = rows["YEAR"]
    assert (year["tier"], year["model_choice"], year["low_confidence"]) == (
        2,
        "BEST_BACKTEST",
        False,
    )
    assert Decimal(year["model_error"]) < Decimal(year["baseline_error"])
    young = rows["YOUNG"]
    assert (young["tier"], young["model_name"], young["model_choice"]) == (
        1,
        "naive",
        "TIER_DEFAULT",
    )
    assert (young["low_confidence"], young["model_error"], young["baseline_error"]) == (
        True,
        None,
        None,
    )
    new = rows["NEW"]
    assert (new["model_choice"], new["low_confidence"]) == ("", None)

    with tenant_context(tenant):
        row = Forecast.objects.get(item__sku="YEAR")
        assert Backtest.objects.get() == row.backtest  # the only item that has one
        assert row.backtest is not None
        stored = stored_backtest(row.backtest)
        assert [m.name for m in stored.models] == ["naive_baseline", *CANDIDATES]
        assert not any(m.covariates for m in stored.models)  # the tenant has no country
        losses = {m.name: m.accuracy.pinball for m in stored.models if m.accuracy}
        assert row.model_name == min(losses, key=losses.__getitem__)
        assert (row.model_error, row.baseline_error) == (
            losses[row.model_name],
            losses["naive_baseline"],
        )
        assert reproduce(row).matches


def test_seasonal_models_compete_only_from_two_years_of_history(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_item(tenant, "YOUNG")
    # One week short of tier 3, exactly two years, and two years without news for 6 weeks.
    make_calibrated(tenant, "ALMOST", weeks=103)
    make_calibrated(tenant, "TWO YEARS", weeks=104)
    make_calibrated(tenant, "STALE", weeks=106, silent=6)
    asked: dict[str, set[str]] = {name: set() for name in SEASONAL_CANDIDATES}
    for name in SEASONAL_CANDIDATES:
        cls = type(registry.create(name))

        def predict(self: Any, requests: Any, name: str = name, real: Any = cls._predict) -> Any:
            asked[name] |= {r.series.key.item for r in requests}
            return real(self, requests)

        monkeypatch.setattr(cls, "_predict", predict)

    run = start(world).json()
    assert run["status"] == "succeeded"
    rows = outcomes(world, run)
    tiers = {sku: row["tier"] for sku, row in rows.items()}
    assert tiers == {"YOUNG": 1, "ALMOST": 2, "TWO YEARS": 3, "STALE": 2}
    with tenant_context(tenant):
        top = Forecast.objects.get(item__sku="TWO YEARS")
        assert asked == dict.fromkeys(SEASONAL_CANDIDATES, {str(top.item_id)})
        for row in Forecast.objects.exclude(tier=1):
            assert row.backtest is not None
            stored = stored_backtest(row.backtest)
            extra = SEASONAL_CANDIDATES if row.tier == 3 else ()
            assert [m.name for m in stored.models] == ["naive_baseline", *CANDIDATES, *extra]
            assert stored.config.step_weeks == (4 if row.tier == 3 else 2)


def test_a_seasonal_forecast_below_tier_3_is_refused(tenant: Tenant) -> None:
    with tenant_context(tenant):
        request = make_request(tenant, "OTHER", 104)
    result = registry.create("seasonal_ets").forecast([request])[0]
    assert result.status is ForecastStatus.OK
    gate = TierResult(
        request.series.key, request.series.as_of, Tier.CALIBRATED, TierStatus.OK, (), ()
    )
    with pytest.raises(ValueError, match="seasonal"):
        ForecastOutcome(gate, request, result)
    ForecastOutcome(replace(gate, tier=Tier.SEASONAL), request, result)


def test_an_item_that_cannot_be_backtested_is_marked(world: World, tenant: Tenant) -> None:
    # Out of stock for the last half year: none of the past dates has a week to compare.
    item = make_calibrated(tenant, "OUT")
    with tenant_context(tenant):
        StockoutPeriod.objects.create(
            item=item,
            location=Location.objects.get(is_default=True),
            start_date=last_full_day() - timedelta(days=7 * 27),
        )
    row = outcomes(world, start(world).json())["OUT"]
    assert (row["tier"], row["status"]) == (2, "OK")
    assert (row["model_choice"], row["low_confidence"]) == ("BACKTEST_NOT_POSSIBLE", True)
    with tenant_context(tenant):
        backtest = Forecast.objects.get().backtest
        assert backtest is not None and backtest.status == BacktestStatus.INSUFFICIENT_DATA


def test_an_item_whose_backtest_raises_fails_alone_and_gets_no_other_model(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bad = make_calibrated(tenant, "BAD")
    make_calibrated(tenant, "GOOD")
    croston = type(registry.create("croston"))
    real = croston._predict

    def predict(self: Any, requests: Any) -> Any:
        if str(bad.pk) in {r.series.key.item for r in requests}:
            raise ZeroDivisionError(PRIVATE)
        return real(self, requests)

    monkeypatch.setattr(croston, "_predict", predict)
    run = start(world).json()
    assert (run["status"], counts(run)) == ("partial", (2, 1, 0, 1))
    rows = outcomes(world, run)
    assert rows["GOOD"]["model_choice"] == "BEST_BACKTEST"
    row = rows["BAD"]
    assert (row["status"], row["tier"], row["model_name"], row["model_choice"]) == (
        "FAILED",
        2,
        "",
        "",
    )
    assert f"item {bad.pk}, backtest failed: ZeroDivisionError" in caplog.text
    assert PRIVATE not in caplog.text
    with tenant_context(tenant):
        stored = Forecast.objects.get(item=bad)
        assert (stored.message, stored.backtest) == ("backtest: ZeroDivisionError", None)
        with pytest.raises(ValueError, match="before a model was chosen"):
            reproduce(stored)


def test_items_are_forecast_together_and_one_that_raises_is_set_apart(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [make_item(tenant, sku) for sku in ("A", "B", "C")]
    naive = type(registry.create("naive"))
    real, sizes = naive._predict, []

    def predict(self: Any, requests: Any) -> Any:
        sizes.append(len(requests))
        return real(self, requests)

    monkeypatch.setattr(naive, "_predict", predict)
    start(world)
    assert sizes == [3]
    break_model(monkeypatch, items[1])
    rows = outcomes(world, start(world).json())
    assert {sku: row["status"] for sku, row in rows.items()} == {
        "A": "OK",
        "B": "FAILED",
        "C": "OK",
    }


def test_chronos2_competes_only_for_a_tenant_that_has_it_on(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_calibrated(tenant, "YEAR")
    make_item(tenant, "YOUNG")
    asked = []

    def predict(self: Any, requests: Any) -> Any:
        asked.append(len(requests))
        return [[Quantiles(4, 4, 5)] * r.horizon_weeks for r in requests]

    monkeypatch.setattr(chronos2.Chronos2, "_predict", predict)
    monkeypatch.setattr(chronos2.Chronos2, "libraries", ())
    start(world)
    assert asked == []
    Tenant.objects.filter(pk=tenant.pk).update(chronos2_enabled=True)
    assert switched_on_models(tenant) == ("chronos2",)
    rows = outcomes(world, start(world).json())
    assert asked[0] == 12  # every past date of the item in one call
    assert rows["YOUNG"]["model_name"] == "naive"
    with tenant_context(tenant):
        backtest = Forecast.objects.filter(item__sku="YEAR").latest("id").backtest
        assert backtest is not None
        assert [m["name"] for m in backtest.results][-1] == "chronos2"


# ---- what contradicts itself is refused ---------------------------------------------------------


@pytest.fixture
def chosen(world: World, tenant: Tenant) -> Forecast:
    make_calibrated(tenant, "YEAR")
    start(world)
    with tenant_context(tenant):
        row: Forecast = Forecast.objects.get()
        return row


@pytest.mark.parametrize(
    "change",
    [
        {"model_choice": ""},
        {"model_choice": "TIER_DEFAULT"},
        {"model_choice": "BACKTEST_NOT_POSSIBLE"},
        {"model_choice": "MADE_UP"},
        {"backtest": None},
        {"model_error": None},
        {"baseline_error": None},
        {"model_choice": "BASELINE_NOT_BEATEN", "covariates": ["holidays"]},
        {"model_name": ""},
        {"model_name": "", "status": "FAILED", "periods": []},
    ],
)
def test_the_database_refuses_a_choice_that_contradicts_itself(
    tenant: Tenant, chosen: Forecast, change: dict[str, Any]
) -> None:
    with tenant_context(tenant):
        chosen.pk = None
        chosen._state.adding = True
        for name, value in change.items():
            setattr(chosen, name, value)
        with pytest.raises(IntegrityError), transaction.atomic():
            chosen.save()


def test_an_outcome_that_contradicts_itself_is_refused(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_calibrated(tenant, "YEAR")
    kept: list[ForecastOutcome] = []
    real = batches.BatchForecaster.outcomes

    def outcomes_of(self: Any, *args: Any) -> Any:
        found = real(self, *args)
        kept.extend(o for o in found if isinstance(o, ForecastOutcome))
        return found

    monkeypatch.setattr(batches.BatchForecaster, "outcomes", outcomes_of)
    start(world)
    (good,) = kept
    assert good.choice is not None
    wrong: list[dict[str, Any]] = [
        {"choice": None},
        {"backtest": None},
        {"choice": replace(good.choice, model_name="other")},
        {"choice": ModelChoice(good.choice.model_name, ChoiceReason.TIER_DEFAULT)},
        {"failure": "x"},
        {"failure": "x", "result": None},
        {"failure": "x", "result": None, "choice": None, "backtest": None, "request": None},
    ]
    for change in wrong:
        with pytest.raises(ValueError):
            replace(good, **change)


def test_support_deletes_a_forecast_before_its_backtest(tenant: Tenant, chosen: Forecast) -> None:
    args: dict[str, Any] = {"tenant_slug": tenant.slug, "apply": True, **WHY}
    backtest: dict[str, Any] = {"kind": "backtest", "ids": [chosen.backtest_id]}
    forecast: dict[str, Any] = {"kind": "forecast", "ids": [chosen.pk]}
    with pytest.raises(SupportRefused, match="1 forecast"):
        delete_records(**backtest, **args)
    delete_records(**forecast, **args)
    delete_records(**backtest, **args)
    with pytest.raises(SupportRefused, match="Restore first: backtest"):
        restore_records(**forecast, **args)
    with tenant_context(tenant), pytest.raises(IntegrityError), transaction.atomic():
        Forecast.objects.with_deleted().filter(pk=chosen.pk).update(deleted_at=None)
    restore_records(**backtest, **args)
    restore_records(**forecast, **args)
