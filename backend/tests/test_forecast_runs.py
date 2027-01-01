"""S3-07 (NFR-1): a run ends in an explicit status, one bad item never hides, failures alert.

Reads across tenants are in the production registry (tests/harness/endpoints.py)."""

from __future__ import annotations

import logging
import threading
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from accounts.models import User
from alerts.messages import MESSAGES
from alerts.models import Alert, Code
from audit.models import AuditEvent
from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.views import CAN_EDIT_DATA, CAN_VIEW
from django.db import IntegrityError, connection, transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override
from forecasts import batches, histories, runs, tasks
from forecasts.messages import ITEM_MESSAGES, RUN_MESSAGES, missing_sales_message
from forecasts.models import Forecast, ForecastRun, RunError
from forecasts.services import reproduce, stored_result
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from kombu.exceptions import OperationalError
from support.services import delete_records
from tenants.api import TenantContextMixin
from tenants.context import tenant_context
from tenants.models import Tenant

from engine import weekly
from engine.forecasting import registry
from engine.stockouts import SeriesKey, SkuStockHistory
from tests.dates import last_full_day, this_monday, today
from tests.harness.routes import enumerate_routes
from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member

PRIVATE = "Client's 12.5 units"  # in an exception, never in a log


@pytest.fixture
def tenant(world: World) -> Tenant:
    """Tenant A without its sample item, so that a test decides what a run finds."""
    with tenant_context(world.a.tenant):
        Item.objects.update(is_active=False)
    return world.a.tenant


def make_item(
    tenant: Tenant,
    sku: str,
    *,
    weeks: int = 20,
    every: int = 1,
    lead_time: int | None = 7,
    silent: int = 0,
    behind: int = 0,
) -> Item:
    """One stock count a week. The last one is `silent` weeks before the last complete week, and the
    sales stop `behind` weeks earlier."""
    with tenant_context(tenant):
        item: Item = Item.objects.create(sku=sku, name=sku, stock_unit="unit")
        at = {"item": item, "location": Location.objects.get(is_default=True)}
        days = [
            this_monday() - timedelta(days=7 * back) for back in range(weeks + silent, silent, -1)
        ]
        Sale.objects.bulk_create(
            Sale(date=day, quantity=3 + i % 4, **at)
            for i, day in enumerate(days[: weeks - behind])
            if i % every == 0
        )
        StockRecord.objects.bulk_create(StockRecord(as_of_date=d, on_hand=20, **at) for d in days)
        if lead_time is not None:
            add_part(item, "Main", lead_time)
        return item


def add_part(item: Item, supplier: str, lead_time: int, **changes: Any) -> SupplierPart:
    part: SupplierPart = SupplierPart.objects.create(
        supplier=Supplier.objects.get_or_create(name=supplier)[0],
        item=item,
        pack_unit="box",
        lead_time_days=lead_time,
        unit_cost=1,
        **changes,
    )
    return part


def start(world: World, role: str = "buyer", **headers: str) -> Any:
    """The raw response. In tests the run happens inside the request (eager Celery)."""
    api = World.client_for(world.a.users[role])
    return api.post(reverse("forecasts:forecastrun-list"), **headers)  # type: ignore[arg-type]


def get(world: World, name: str, **params: Any) -> list[dict[str, Any]]:
    api = World.client_for(world.a.users["viewer"])
    response = api.get(reverse(name), params)
    assert response.status_code == 200, response.content
    results: list[dict[str, Any]] = response.json()["results"]
    return results


def outcomes(world: World, run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["item_sku"]: row for row in get(world, "forecasts:forecast-list", run=run["id"])}


def counts(run: dict[str, Any]) -> tuple[Any, ...]:
    names = ("total_items", "forecast_items", "insufficient_items", "failed_items")
    return tuple(run[name] for name in names)


def break_model(monkeypatch: pytest.MonkeyPatch, *items: Item) -> None:
    """The model raises for these items, as a bug in a library or in ours would."""
    naive = type(registry.create("naive"))
    real = naive._predict

    def predict(self: Any, requests: Any) -> Any:
        if {int(r.series.key.item) for r in requests} & {item.pk for item in items}:
            raise ZeroDivisionError(PRIVATE)
        return real(self, requests)

    monkeypatch.setattr(naive, "_predict", predict)


# ---- the endings --------------------------------------------------------------------------------


def test_a_run_forecasts_every_active_item(world: World, tenant: Tenant) -> None:
    make_item(tenant, "STEADY")
    make_item(tenant, "RARE", weeks=60, every=3)
    make_item(tenant, "NEW", weeks=3)
    response = start(world)
    assert response.status_code == 202
    run = response.json()
    assert (run["status"], run["error"], run["data_cutoff"]) == (
        "succeeded",
        None,
        last_full_day().isoformat(),
    )
    assert counts(run) == (3, 2, 1, 0)
    assert run["started_at"] and run["finished_at"]

    rows = outcomes(world, run)
    steady = rows["STEADY"]
    assert (steady["status"], steady["message"], steady["tier"]) == ("OK", "", 1)
    assert (steady["model_name"], steady["horizon_weeks"]) == ("naive", 2)
    assert [p["week_start"] for p in steady["periods"]] == [
        (this_monday() + timedelta(days=7 * i)).isoformat() for i in range(2)
    ]
    assert rows["RARE"]["model_name"] == "tsb"
    new = rows["NEW"]
    assert (new["status"], new["tier"], new["periods"]) == ("INSUFFICIENT_DATA", 0, [])
    assert new["message"] == str(ITEM_MESSAGES["INSUFFICIENT_DATA"])
    assert get(world, "alerts:alert-list") == []

    with tenant_context(tenant):
        for row in Forecast.objects.filter(run_id=run["id"], status="OK"):
            assert reproduce(row).matches
        events = AuditEvent.objects.filter(correlation_id=f"forecast-run-{run['id']}")
        assert [(e.event_type, e.actor_id is None) for e in events.order_by("id")] == [
            ("forecast_run.requested", False),
            ("forecast.created", False),
            ("forecast_run.completed", False),
        ]


def test_one_item_that_raises_makes_the_run_partial_and_alerts(
    world: World,
    tenant: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = make_item(tenant, "BAD")
    make_item(tenant, "GOOD")
    break_model(monkeypatch, bad)
    with caplog.at_level(logging.INFO):
        run = start(world).json()
    assert (run["status"], run["error"], counts(run)) == ("partial", None, (2, 1, 0, 1))
    rows = outcomes(world, run)
    assert rows["GOOD"]["status"] == "OK"
    assert (rows["BAD"]["status"], rows["BAD"]["periods"]) == ("FAILED", [])
    assert rows["BAD"]["model_name"] == "naive"  # no other model took its place
    assert rows["BAD"]["message"] == str(ITEM_MESSAGES["FAILED"])
    assert [r["item_sku"] for r in get(world, "forecasts:forecast-list", status="FAILED")] == [
        "BAD"
    ]
    with tenant_context(tenant):
        assert Forecast.objects.get(item=bad).message == "ZeroDivisionError"
    # The log finds the place; the message of the exception could quote the client's data.
    assert f"item {bad.pk}, model naive failed: ZeroDivisionError" in caplog.text
    assert PRIVATE not in caplog.text

    (alert,) = get(world, "alerts:alert-list")
    assert alert["code"] == "forecast_run_partial"
    assert alert["params"] == {"run": run["id"], "failed": 1, "total": 2}
    assert "1 of 2 items failed" in alert["message"]


def test_an_item_that_raises_before_its_tier_fails_alone(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = make_item(tenant, "BAD")
    make_item(tenant, "GOOD")
    real = weekly.build_weekly_series

    def build(history: Any, **options: Any) -> Any:
        if history.key.item == str(bad.pk):
            raise OverflowError("x")
        return real(history, **options)

    monkeypatch.setattr(batches, "build_weekly_series", build)
    run = start(world).json()
    assert (run["status"], counts(run)) == ("partial", (2, 1, 0, 1))
    row = outcomes(world, run)["BAD"]
    assert (row["status"], row["tier"], row["tier_status"]) == ("FAILED", None, "")
    assert row["model_name"] == ""
    with tenant_context(tenant):
        stored = Forecast.objects.get(item=bad)
        assert stored.message == "OverflowError"
        with pytest.raises(ValueError, match="it failed"):
            reproduce(stored)


def test_a_run_without_any_forecast_because_of_errors_is_failed(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    break_model(monkeypatch, make_item(tenant, "BAD"))
    make_item(tenant, "NEW", weeks=3)
    run = start(world, HTTP_ACCEPT_LANGUAGE="es").json()
    assert (run["status"], run["error"]["code"]) == ("failed", "no_forecasts")
    assert run["error"]["message"].startswith("Ningún artículo obtuvo un pronóstico")
    assert counts(run) == (2, 0, 1, 1)
    (alert,) = get(world, "alerts:alert-list")
    assert alert["code"] == "forecast_run_failed"
    assert alert["params"] == {"run": run["id"], "reason": "no_forecasts"}


def test_items_without_enough_data_are_not_a_failure(world: World, tenant: Tenant) -> None:
    make_item(tenant, "NEW", weeks=3)
    run = start(world).json()
    assert (run["status"], counts(run)) == ("succeeded", (1, 0, 1, 0))


@pytest.mark.parametrize("missing", ["no_active_items", "no_default_location"])
def test_a_run_with_nothing_to_work_on_fails_out_loud(
    world: World, tenant: Tenant, missing: str
) -> None:
    if missing == "no_default_location":
        make_item(tenant, "GOOD")
        with tenant_context(tenant):
            Location.objects.update(is_default=False)
    run = start(world).json()
    assert (run["status"], run["error"]["code"]) == ("failed", missing)
    assert len(get(world, "alerts:alert-list")) == 1


def test_an_error_outside_the_items_fails_the_run_and_keeps_what_was_saved(
    world: World,
    tenant: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    make_item(tenant, "FIRST")
    make_item(tenant, "SECOND")
    monkeypatch.setattr(runs, "BATCH", 1)
    real, calls = histories.read_records, []

    def read(ids: Any, **options: Any) -> Any:
        calls.append(ids)
        if len(calls) == 2:
            raise ConnectionError(PRIVATE)
        return real(ids, **options)

    monkeypatch.setattr(runs, "read_records", read)
    with caplog.at_level(logging.INFO):
        run = start(world).json()
    assert (run["status"], run["error"]["code"]) == ("failed", "run_failed")
    assert counts(run) == (2, 1, 0, 0)
    assert list(outcomes(world, run)) == ["FIRST"]
    assert "ConnectionError" in caplog.text and PRIVATE not in caplog.text
    assert get(world, "alerts:alert-list")[0]["params"]["reason"] == "run_failed"


def test_a_run_that_takes_too_long_ends(world: World, tenant: Tenant, settings: Any) -> None:
    make_item(tenant, "GOOD")
    settings.FORECAST_RUN_MAX_MINUTES = -1
    run = start(world).json()
    assert (run["status"], run["error"]["code"]) == ("failed", "timed_out")


# ---- one run at a time, and runs that lose their worker -----------------------------------------


@pytest.fixture
def no_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """The task is sent and nobody takes it."""
    monkeypatch.setattr(tasks.run_forecasts, "delay", lambda *args, **kwargs: None)


def age(tenant: Tenant, **ago: float) -> None:
    with tenant_context(tenant):
        ForecastRun.objects.update(heartbeat_at=timezone.now() - timedelta(**ago))


def test_a_second_run_is_refused_until_the_first_ends(
    world: World, tenant: Tenant, no_worker: None
) -> None:
    run = start(world).json()
    assert (run["status"], run["total_items"]) == ("queued", None)
    refused = start(world)
    assert (refused.status_code, refused.json()["code"]) == (409, "forecast_run_in_progress")
    with tenant_context(tenant):
        assert ForecastRun.objects.count() == 1
        first = ForecastRun.objects.get()
        with pytest.raises(IntegrityError), transaction.atomic():  # also in the database
            ForecastRun.objects.create(
                data_cutoff=last_full_day(),
                review_period_days=7,
                created_by=first.created_by,
                created_at=timezone.now(),
                heartbeat_at=timezone.now(),
            )
    with tenant_context(world.b.tenant):  # another tenant is not held up
        assert runs.create_run(world.b.users["buyer"]).status == "queued"


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks (PostgreSQL)")
def test_two_requests_at_the_same_moment_make_one_run(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    user = member(User.objects.create_user("race@example.com", PASSWORD), tenant, "buyer").user
    barrier = threading.Barrier(2)
    monkeypatch.setattr(runs, "sweep", lambda: barrier.wait(20))
    results: list[str] = []

    def request() -> None:
        try:
            with tenant_context(tenant):
                results.append(runs.create_run(user).status)
        except runs.RunInProgress:
            results.append("refused")
        finally:
            connection.close()

    threads = [threading.Thread(target=request) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["queued", "refused"]


@pytest.mark.parametrize(("status", "minutes"), [("queued", 6 * 60), ("running", 30)])
def test_a_silent_run_is_failed_by_the_sweep(
    world: World, tenant: Tenant, no_worker: None, status: str, minutes: int
) -> None:
    run_id = start(world).json()["id"]
    with tenant_context(tenant):
        ForecastRun.objects.update(status=status)
    age(tenant, minutes=minutes - 1)
    assert tasks.sweep_forecast_runs() == 0
    age(tenant, minutes=minutes + 1)
    assert tasks.sweep_forecast_runs() == 1
    (run,) = get(world, "forecasts:forecastrun-list")
    assert (run["id"], run["status"], run["error"]["code"]) == (run_id, "failed", "stalled")
    assert get(world, "alerts:alert-list")[0]["params"] == {"run": run_id, "reason": "stalled"}


def test_a_new_run_does_not_wait_for_the_sweep(
    world: World, tenant: Tenant, no_worker: None
) -> None:
    start(world)
    age(tenant, days=1)
    assert start(world).status_code == 202
    assert [r["status"] for r in get(world, "forecasts:forecastrun-list")] == ["queued", "failed"]


def test_the_sweep_goes_on_after_a_tenant_that_fails(
    world: World, tenant: Tenant, no_worker: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    start(world)
    age(tenant, days=1)
    real, calls = runs.sweep, []

    def sweep() -> int:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError
        return real()

    monkeypatch.setattr(runs, "sweep", sweep)
    with pytest.raises(tasks.SweepFailed, match="1 tenants"):
        tasks.sweep_forecast_runs()
    assert len(calls) == Tenant.objects.count() > 2


def test_a_task_that_is_delivered_twice_works_once(world: World, tenant: Tenant) -> None:
    make_item(tenant, "GOOD")
    run = start(world).json()
    with tenant_context(tenant):
        assert runs.execute(run["id"]) == "succeeded"
        assert Forecast.objects.count() == 1


def test_a_worker_whose_run_was_given_up_saves_nothing_more(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_item(tenant, "GOOD")
    real = histories.read_records

    def read(ids: Any, **options: Any) -> Any:
        runs.fail(ForecastRun.objects.get(), RunError.STALLED)
        return real(ids, **options)

    monkeypatch.setattr(runs, "read_records", read)
    run = start(world).json()
    assert (run["status"], run["error"]["code"], counts(run)) == ("failed", "stalled", (1, 0, 0, 0))
    assert outcomes(world, run) == {}
    assert len(get(world, "alerts:alert-list")) == 1


def test_when_the_queue_is_down_the_run_fails_out_loud(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("redis is down")

    monkeypatch.setattr(tasks.run_forecasts, "delay", down)
    response = start(world)
    assert (response.status_code, response.json()["code"]) == (503, "queue_unavailable")
    (run,) = get(world, "forecasts:forecastrun-list")
    assert (run["status"], run["error"]["code"]) == ("failed", "queue_unavailable")
    assert len(get(world, "alerts:alert-list")) == 1


# ---- who may do what ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "status"), [("admin", 202), ("buyer", 202), ("approver", 403), ("viewer", 403)]
)
def test_only_those_who_edit_data_start_a_run(
    world: World, tenant: Tenant, no_worker: None, role: str, status: int
) -> None:
    assert start(world, role).status_code == status
    with tenant_context(tenant):
        assert ForecastRun.objects.count() == (status == 202)


def test_every_route_names_its_permission() -> None:
    seen: dict[str, set[str]] = {}
    for route in enumerate_routes("config.urls"):
        if route.name is None or not route.name.startswith(("forecasts:", "alerts:")):
            continue
        view_class: Any = getattr(route.callback, "cls", None)
        assert issubclass(view_class, TenantContextMixin)
        methods = set(getattr(route.callback, "actions", {})) - {"head"}
        seen[route.name] = methods
        for method in methods:
            view = view_class()
            view.request = RequestFactory().generic(method.upper(), "/")
            needed = CAN_VIEW if method == "get" else CAN_EDIT_DATA
            assert [type(p) for p in view.get_permissions()] == [needed]
    assert seen == {
        "forecasts:forecastrun-list": {"get", "post"},
        "forecasts:forecastrun-detail": {"get"},
        "forecasts:forecastrun-tier-report": {"get"},
        "forecasts:forecastrun-tier-report-csv": {"get"},
        "forecasts:forecast-list": {"get"},
        "forecasts:forecast-detail": {"get"},
        "alerts:alert-list": {"get"},
    }


def test_a_run_sees_and_writes_its_own_tenant_only(world: World, tenant: Tenant) -> None:
    make_item(tenant, "MINE")
    make_item(world.b.tenant, "THEIRS")
    run = start(world).json()
    assert list(outcomes(world, run)) == ["MINE"]
    with tenant_context(world.b.tenant):
        assert not Forecast.objects.exists() and not ForecastRun.objects.exists()
        with pytest.raises(ForecastRun.DoesNotExist):
            runs.execute(run["id"])


# ---- sales that the client has not imported yet --------------------------------------------------


def test_a_run_starts_after_the_last_imported_week_and_names_the_missing_ones(
    world: World, tenant: Tenant
) -> None:
    make_item(tenant, "LATE", behind=2)
    make_item(tenant, "QUIET", behind=5)  # sold nothing in the last 3 imported weeks
    run = start(world).json()
    first = this_monday() - timedelta(days=14)
    missing = run["missing_sales"]
    assert run["status"] == "succeeded"
    assert (missing["first_day"], missing["last_day"], missing["weeks"]) == (
        first.isoformat(),
        (this_monday() - timedelta(days=1)).isoformat(),
        2,
    )
    rows = outcomes(world, run)
    for row in rows.values():
        # The 2 missing weeks, then lead time plus review period.
        assert (row["status"], row["horizon_weeks"]) == ("OK", 4)
        assert [p["week_start"] for p in row["periods"]] == [
            (first + timedelta(days=7 * i)).isoformat() for i in range(4)
        ]
        assert row["data_cutoff"] == last_full_day().isoformat()
    with tenant_context(tenant):
        for stored in Forecast.objects.select_related("item"):
            assert stored_result(stored).missing_weeks == 2
            assert reproduce(stored).matches
            sold = [Decimal(value) for value in stored.inputs["sold"]]
            zeros = 3 if stored.item.sku == "QUIET" else 0
            assert len(sold) == 18
            assert [value == 0 for value in sold] == [False] * (18 - zeros) + [True] * zeros


@pytest.mark.parametrize("active", [True, False])
def test_one_item_with_sales_makes_a_week_imported(
    world: World, tenant: Tenant, active: bool
) -> None:
    make_item(tenant, "QUIET", behind=2)
    sold_item = make_item(tenant, "SOLD")
    with tenant_context(tenant):
        Item.objects.filter(pk=sold_item.pk).update(is_active=active)
    run = start(world).json()
    assert run["missing_sales"] is None
    quiet = outcomes(world, run)["QUIET"]
    assert (quiet["horizon_weeks"], quiet["periods"][0]["week_start"]) == (
        2,
        this_monday().isoformat(),
    )
    with tenant_context(tenant):
        sold = Forecast.objects.get(item__sku="QUIET").inputs["sold"]
        assert [Decimal(value) for value in sold[-2:]] == [0, 0]


def test_the_sales_of_another_tenant_do_not_make_a_week_imported(
    world: World, tenant: Tenant
) -> None:
    make_item(tenant, "LATE", behind=1)
    make_item(world.b.tenant, "THEIRS")
    assert start(world).json()["missing_sales"]["weeks"] == 1


def test_the_backtest_and_the_covariates_cover_the_missing_weeks_too(
    world: World, tenant: Tenant
) -> None:
    item = make_item(tenant, "LONG", weeks=80, behind=3)
    Tenant.objects.filter(pk=tenant.pk).update(country_code="DO")
    with tenant_context(tenant):
        Purchase.objects.create(
            item=item,
            location=Location.objects.get(is_default=True),
            supplier=Supplier.objects.get(name="Main"),
            ordered_date=this_monday() - timedelta(days=7 * 80),
            received_date=this_monday() - timedelta(days=7 * 79),
            quantity=1,
            unit_cost=1,
        )
    row = outcomes(world, start(world).json())["LONG"]
    assert (row["status"], row["tier"], row["horizon_weeks"]) == ("OK", 2, 5)
    with tenant_context(tenant):
        stored = Forecast.objects.get(item=item)
        assert reproduce(stored).matches
        tested = stored.backtest
        assert tested is not None
        assert (tested.status, tested.horizon_weeks) == ("OK", 5)
        calendar = tested.inputs["covariates"]
        assert calendar and all((len(c["past"]), len(c["future"])) == (77, 5) for c in calendar)


def test_a_client_without_any_sale_has_no_missing_weeks(world: World, tenant: Tenant) -> None:
    make_item(tenant, "NEW", weeks=0)
    with tenant_context(tenant):
        Sale.objects.update(date=today())  # after the cutoff
    run = start(world).json()
    assert (run["status"], run["missing_sales"], counts(run)) == ("succeeded", None, (1, 0, 1, 0))


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("en", "No sales are recorded from Dec. 14, 2026 to Dec. 27, 2026 (weeks: 2)."),
        (
            "es",
            "No hay ventas registradas del 14 de diciembre de 2026 al 27 de diciembre de 2026 "
            "(semanas: 2).",
        ),
    ],
)
def test_the_warning_names_the_missing_weeks_in_each_language(language: str, text: str) -> None:
    run = ForecastRun(last_sales_date=date(2026, 12, 9), data_cutoff=date(2026, 12, 29))
    with override(language):
        assert missing_sales_message(run.missing_sales_weeks).startswith(text)


# ---- what the engine gets to see ----------------------------------------------------------------


def test_the_records_are_read_up_to_the_cutoff_and_without_deleted_ones(
    world: World, tenant: Tenant
) -> None:
    day = date(2026, 3, 2)
    late = day + timedelta(days=1)
    empty = make_item(tenant, "EMPTY", weeks=0, lead_time=None)
    item = make_item(tenant, "FULL", weeks=0, lead_time=None)
    with tenant_context(tenant):
        location = Location.objects.get(is_default=True)
        at = {"item": item, "location": location}
        supplier = Supplier.objects.create(name="Acme")
        for when in (day, late):
            Sale.objects.create(date=when, quantity="2.5", **at)
            StockRecord.objects.create(as_of_date=when, on_hand=0, is_stockout=True, **at)
            StockAdjustment.objects.create(date=when, delta="-1.5", reason="loss", **at)
            StockoutPeriod.objects.create(start_date=when, **at)
            Purchase.objects.create(
                ordered_date=when,
                received_date=late,
                quantity=1,
                unit_cost=1,
                supplier=supplier,
                **at,
            )
        gone = Sale.objects.create(date=day, quantity=99, **at)
    delete_records(
        tenant_slug=tenant.slug,
        kind="sale",
        ids=[gone.pk],
        reason="created by mistake",
        ticket="T-1",
        operator="Dana Support",
        apply=True,
    )
    with tenant_context(tenant):
        records = histories.read_records([item.pk, empty.pk], location_id=location.pk, cutoff=day)
    full = records[item.pk]
    stock = full.history.stock
    assert full.history.key == SeriesKey(str(item.pk), str(location.pk))
    assert [(s.date, str(s.quantity)) for s in full.history.sales] == [(day, "2.500")]
    assert [(c.as_of_date, c.on_hand, c.is_stockout) for c in stock.counts] == [(day, 0, True)]
    assert [(a.date, str(a.delta)) for a in stock.adjustments] == [(day, "-1.500")]
    assert [(p.start, p.end) for p in stock.recorded_periods] == [(day, None)]
    assert [(p.ordered, p.received) for p in full.purchases] == [(day, late)]
    nothing = records[empty.pk]
    assert nothing.history.stock == SkuStockHistory(nothing.history.key, [], [], [])
    assert (nothing.history.sales, nothing.purchases) == ([], ())


def test_the_lead_time_is_the_longest_that_an_order_can_have(tenant: Tenant) -> None:
    item = make_item(tenant, "GOOD", lead_time=None)

    def lead_time() -> int | None:
        location = Location.objects.get(is_default=True)
        found = histories.read_records([item.pk], location_id=location.pk, cutoff=last_full_day())
        return found[item.pk].lead_time_days

    with tenant_context(tenant):
        assert lead_time() is None
        add_part(item, "Fast", 5)
        add_part(item, "Slow", 20)
        add_part(item, "Stopped", 90, is_active=False)
        add_part(item, "Closed", 60)
        Supplier.objects.filter(name="Closed").update(is_active=False)
        assert lead_time() == 20


def test_without_a_lead_time_there_is_no_forecast_and_the_item_says_why(
    world: World, tenant: Tenant
) -> None:
    make_item(tenant, "NO-SUPPLIER", lead_time=None)
    row = outcomes(world, start(world).json())["NO-SUPPLIER"]
    assert (row["status"], row["tier"]) == ("INSUFFICIENT_DATA", 0)
    assert row["tier_needs"] == [
        {
            "code": "SUPPLIER_LEAD_TIME",
            "have": None,
            "required": None,
            "message": "Add an active supplier part with its lead time.",
        }
    ]


# ---- texts and the database ---------------------------------------------------------------------


def test_every_code_has_a_text() -> None:
    assert set(RUN_MESSAGES) == set(RunError.values)
    assert set(MESSAGES) == set(Code.values)


@pytest.mark.parametrize(
    "change",
    [
        {"status": "done"},
        {"status": "failed", "finished_at": timezone.now()},
        {"error_code": "stalled"},
        {"finished_at": timezone.now()},
        {"status": "succeeded"},
    ],
)
def test_the_database_refuses_a_run_that_contradicts_itself(
    world: World, tenant: Tenant, no_worker: None, change: dict[str, Any]
) -> None:
    start(world)
    with tenant_context(tenant), pytest.raises(IntegrityError), transaction.atomic():
        ForecastRun.objects.update(**change)


def test_the_database_refuses_an_alert_it_does_not_know(tenant: Tenant) -> None:
    with tenant_context(tenant), pytest.raises(IntegrityError), transaction.atomic():
        Alert.objects.create(code="made_up")


@pytest.mark.parametrize(
    "change", [{"tier_status": "OK"}, {"status": "INSUFFICIENT_DATA"}, {"model_name": "naive"}]
)
def test_only_a_failure_can_lack_a_tier(tenant: Tenant, change: dict[str, Any]) -> None:
    item = make_item(tenant, "X", weeks=0)
    values: dict[str, Any] = {
        "tier_status": "",
        "tier_reasons": [],
        "tier_needs": [],
        "status": "FAILED",
    }
    with tenant_context(tenant):
        values |= {"item": item, "location": Location.objects.get(), "data_cutoff": last_full_day()}
        Forecast.objects.create(**values)
        with pytest.raises(IntegrityError), transaction.atomic():
            Forecast.objects.create(**values | change)
