"""S4-02 (FR-C4): the holidays of the tenant's country reach the models that take them, and a
forecast uses them only if they won its backtest."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from audit.models import AuditEvent
from catalog.models import Item
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from forecasts.backtests import stored_backtest
from forecasts.models import Forecast
from forecasts.services import reproduce
from history.models import Sale
from tenants.context import tenant_context
from tenants.models import Tenant

from engine.calendar_covariates import public_holidays
from engine.selection import CANDIDATES
from tests.dates import last_full_day
from tests.harness.world import World
from tests.test_forecast_runs import counts, make_item, outcomes, start
from tests.test_forecast_runs import tenant as tenant
from tests.test_model_choice import make_calibrated

NAMES = ["holidays", "holidays_next_week", "month_end"]


def set_country(tenant: str, country: str) -> str:
    out = StringIO()
    call_command("set_tenant_country", "--tenant", tenant, "--country", country, stdout=out)
    return out.getvalue()


def events(tenant: Tenant) -> list[AuditEvent]:
    with tenant_context(tenant):
        return list(AuditEvent.objects.filter(event_type="tenant.country_changed").order_by("id"))


def sell_more_on_holidays(tenant: Tenant, item: Item) -> None:
    with tenant_context(tenant):
        sales = Sale.objects.filter(item=item)
        free = public_holidays("DO", last_full_day() - timedelta(days=800), last_full_day())
        for sale in sales:
            week = {sale.date + timedelta(days=i) for i in range(7)}  # every sale is on a Monday
            Sale.objects.filter(pk=sale.pk).update(quantity=20 + 60 * len(week & free))


# ---- the run -------------------------------------------------------------------------------------


def test_an_item_that_follows_the_holidays_is_forecast_with_them(
    world: World, tenant: Tenant
) -> None:
    item = make_calibrated(tenant, "PARTY")
    sell_more_on_holidays(tenant, item)
    make_item(tenant, "YOUNG")
    without = start(world).json()
    assert without["holiday_country"] == ""
    assert outcomes(world, without)["PARTY"]["covariates"] == []

    set_country(tenant.slug, "DO")
    run = start(world).json()
    assert (run["status"], run["holiday_country"], counts(run)) == ("succeeded", "DO", (2, 2, 0, 0))
    rows = outcomes(world, run)
    party = rows["PARTY"]
    assert (party["model_name"], party["model_choice"]) == ("arima_011", "BEST_BACKTEST")
    assert party["covariates"] == NAMES
    assert rows["YOUNG"]["covariates"] == []  # tier 1 has no backtest that they could win

    with tenant_context(tenant):
        row = Forecast.objects.get(run_id=run["id"], item=item)
        assert row.backtest is not None
        tested = [(m.name, m.covariates) for m in stored_backtest(row.backtest).models]
        assert tested == [
            ("naive_baseline", ()),
            *((name, ()) for name in CANDIDATES),
            ("arima_011", tuple(NAMES)),
        ]
        assert [c["name"] for c in row.inputs["covariates"]] == NAMES
        assert [len(c["future"]) for c in row.inputs["covariates"]] == [row.horizon_weeks] * 3
        assert reproduce(row).matches


def test_an_item_that_does_not_is_forecast_without_them(world: World, tenant: Tenant) -> None:
    set_country(tenant.slug, "DO")
    item = make_calibrated(tenant, "PLAIN")
    with tenant_context(tenant):
        Sale.objects.filter(item=item).update(quantity=5)
    row = outcomes(world, start(world).json())["PLAIN"]
    assert (row["status"], row["model_choice"], row["covariates"]) == (
        "OK",
        "BASELINE_NOT_BEATEN",
        [],
    )
    with tenant_context(tenant):
        stored = Forecast.objects.get()
        assert stored.inputs["covariates"] == []
        assert stored.backtest is not None
        # What was tried is on record, also when it lost.
        assert [c["name"] for c in stored.backtest.inputs["covariates"]] == NAMES
        assert stored.backtest.results[-1]["covariates"] == NAMES
        assert reproduce(stored).matches


# ---- the country ---------------------------------------------------------------------------------


def test_the_country_belongs_to_one_tenant_and_is_audited(world: World) -> None:
    a, b = world.a.tenant, world.b.tenant
    assert "country: DO (before: none)" in set_country(a.slug, "DO")
    assert "country: US (before: DO)" in set_country(a.slug, "US")
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.country_code, b.country_code) == ("US", None)
    first, second = events(a)
    assert first.actor_id is None
    assert first.payload["changes"] == {"country_code": {"old": None, "new": "DO"}}
    assert second.payload["changes"] == {"country_code": {"old": "DO", "new": "US"}}
    assert events(b) == []


def test_refusals_write_nothing(world: World) -> None:
    set_country(world.a.tenant.slug, "DO")
    for country in ("XX", "do", "DOM", ""):
        with pytest.raises(CommandError, match="country_unknown"):
            set_country(world.b.tenant.slug, country)
    with pytest.raises(CommandError, match="no_change"):
        set_country(world.a.tenant.slug, "DO")
    with pytest.raises(CommandError, match="tenant_not_found"):
        set_country("nobody", "DO")
    Tenant.objects.filter(pk=world.b.tenant.pk).update(is_active=False)
    with pytest.raises(CommandError, match="tenant_inactive"):
        set_country(world.b.tenant.slug, "DO")
    assert (len(events(world.a.tenant)), events(world.b.tenant)) == (1, [])


@pytest.mark.parametrize("code", ["do", "D", "D1", ""])
def test_the_database_refuses_what_is_no_country_code(world: World, code: Any) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Tenant.objects.filter(pk=world.a.tenant.pk).update(country_code=code)
