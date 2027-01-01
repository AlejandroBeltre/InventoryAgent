"""S4-07 (FR-D3, FR-D4): forecasts become one draft purchase order per supplier, every item gets an
outcome, and each line can be explained from its stored numbers alone.

Reads across tenants are in the production registry (tests/harness/endpoints.py)."""

from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from accounts.models import User
from accounts.step_up import FreshMfa
from alerts.models import Alert
from audit.models import AuditEvent
from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.services import lock_active_rows
from catalog.units import UNITS
from catalog.views import CAN_VIEW
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from forecasts import services as forecast_services
from forecasts.models import Forecast, ForecastRun
from history.models import Purchase, Sale, StockAdjustment, StockRecord
from policies.models import PolicySettings
from proposals import explanations, planning, services
from proposals.messages import REASON_MESSAGES
from proposals.models import ItemPlan, Proposal, ProposalLine, ProposalRun, Reason
from proposals.positions import StockPosition, read_positions
from proposals.sourcing import choose_part
from proposals.views import CAN_CANCEL, CAN_CREATE_PO, CAN_DECIDE, CAN_PLACE
from tenants.context import tenant_context
from tenants.models import Tenant

from engine.policy import PolicyReason
from tests.dates import last_full_day, this_monday, today
from tests.harness.routes import enumerate_routes
from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.test_forecast_runs import make_item as make_history
from tests.test_forecast_runs import start
from tests.test_model_choice import make_calibrated

PRIVATE = "Client's 12.5 units"  # in an exception, never in a log


@pytest.fixture
def tenant(world: World) -> Tenant:
    """Tenant A without its sample item, inside its context, with a completed forecast run."""
    tenant = world.a.tenant
    with tenant_context(tenant):
        Item.objects.update(is_active=False)
        forecast_run(world.a.users["buyer"])
    return tenant


def forecast_run(user: Any, cutoff: date | None = None) -> ForecastRun:
    now = timezone.now()
    run: ForecastRun = ForecastRun.objects.create(
        status="succeeded",
        data_cutoff=cutoff or last_full_day(),
        review_period_days=7,
        created_by=user,
        created_at=now,
        heartbeat_at=now,
        finished_at=now,
    )
    return run


def part(item: Item, supplier: str = "Main", **fields: Any) -> SupplierPart:
    values = {"moq": 1, "pack_size": 12, "lead_time_days": 7, "unit_cost": "2.5000", **fields}
    made: SupplierPart = SupplierPart.objects.create(
        supplier=Supplier.objects.get_or_create(name=supplier)[0],
        item=item,
        pack_unit="box",
        **values,
    )
    return made


def add_forecast(
    item: Item, *, first: date | None = None, weeks: int = 4, **fields: Any
) -> Forecast:
    """10 a week, certain: low, median and high are the same, so the totals are easy to follow."""
    first = first or this_monday()
    periods = [
        {
            "week_start": (first + timedelta(weeks=i)).isoformat(),
            "low": "10.000",
            "median": "10.000",
            "high": "10.000",
        }
        for i in range(weeks)
    ]
    values: dict[str, Any] = {
        "status": "OK",
        "model_name": "naive",
        "model_choice": "TIER_DEFAULT",
        "horizon_weeks": weeks,
        "low_level": 0.1,
        "high_level": 0.9,
        "periods": periods,
        "tier": 1,
        "tier_status": "OK",
        "tier_reasons": [],
        **fields,
    }
    forecast: Forecast = Forecast.objects.create(
        run=ForecastRun.objects.latest("id"),
        item=item,
        location=Location.objects.get(is_default=True),
        data_cutoff=last_full_day(),
        tier_needs=[],
        **values,
    )
    return forecast


NOTHING: dict[str, Any] = {"model_name": "", "model_choice": "", "periods": []}
TIER_0: dict[str, Any] = {
    **NOTHING,
    "tier": 0,
    "tier_status": "INSUFFICIENT_DATA",
    "status": "INSUFFICIENT_DATA",
    "horizon_weeks": None,
    "low_level": None,
    "high_level": None,
}


def make_item(sku: str, *, stock: int | None = 5, parts: bool = True, **fields: Any) -> Item:
    """An item with a forecast that needs 20 for its two weeks."""
    item: Item = Item.objects.create(sku=sku, name=f"name {sku}", stock_unit="bag")
    if stock is not None:
        count(item, stock)
    if parts:
        part(item)
    add_forecast(item, **fields)
    return item


def at(item: Item) -> dict[str, Any]:
    return {"item": item, "location": Location.objects.get(is_default=True)}


def day_of_count() -> date:
    return this_monday() - timedelta(days=10)


def count(item: Item, level: Any, day: date | None = None) -> None:
    StockRecord.objects.create(as_of_date=day or day_of_count(), on_hand=level, **at(item))


def buy(item: Item, quantity: Any, ordered: date, received: date | None = None) -> None:
    Purchase.objects.create(
        supplier=Supplier.objects.get_or_create(name="Main")[0],
        ordered_date=ordered,
        received_date=received,
        quantity=quantity,
        unit_cost=1,
        **at(item),
    )


def generate(world: World, role: str = "buyer", **headers: str) -> Any:
    api = World.client_for(world.a.users[role])
    return api.post(reverse("proposals:proposalrun-list"), **headers)  # type: ignore[arg-type]


def get(world: World, name: str, language: str = "en", **params: Any) -> list[dict[str, Any]]:
    api = World.client_for(world.a.users["viewer"])
    response = api.get(reverse(f"proposals:{name}-list"), params, HTTP_ACCEPT_LANGUAGE=language)
    assert response.status_code == 200, response.content
    results: list[dict[str, Any]] = response.json()["results"]
    return results


def plan_of(item: Item) -> ItemPlan:
    plan: ItemPlan = ItemPlan.objects.get(item=item)
    return plan


# ---- from forecasts to proposals ----------------------------------------------------------------


def test_each_supplier_gets_one_draft_order_with_its_lines(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        rice, beans, oil = (make_item(sku) for sku in ("RICE", "BEANS", "OIL"))
        make_item("FULL", stock=500)
        SupplierPart.objects.filter(item=oil).update(is_active=False)
        part(oil, "Other", pack_size=1, unit_cost="0.3333")
        tenant.currency_code = "DOP"
        tenant.save()
    response = generate(world)
    assert response.status_code == 201, response.content
    run = response.json()
    names = ("total_items", "order_items", "no_order_items", "insufficient_items", "failed_items")
    assert [run[name] for name in names] == [4, 3, 1, 0, 0]
    assert run["as_of"] == today().isoformat()

    assert len(get(world, "itemplan", ordered="true")) == 3
    assert len(get(world, "itemplan", ordered="false")) == 1

    proposals = {p["supplier_name"]: p for p in get(world, "proposal", run=run["id"])}
    main, other = proposals["Main"], proposals["Other"]
    assert len(proposals) == 2
    assert (main["state"], main["currency_code"], main["line_count"]) == ("proposed", "DOP", 2)
    assert (main["total"], other["total"]) == ("120.00", "5.00")  # 2 x 24 x 2.50; 15 x 0.3333

    lines = get(world, "proposalline", proposal=main["id"])
    assert [line["item"] for line in lines] == [rice.pk, beans.pk]
    # 20 needed, 5 there: 15 missing, so 2 packs of 12.
    assert (lines[0]["quantity"], lines[0]["unit_cost"], lines[0]["amount"]) == (
        "24.000",
        "2.5000",
        "60.00",
    )
    with tenant_context(tenant):
        plan = plan_of(rice)
        assert lines[0]["plan"]["formula_version"] == plan.formula_version == "reorder-1"
        assert lines[0]["plan"]["forecast"] == Forecast.objects.get(item=rice).pk
    assert (plan.source, plan.status, plan.reason) == ("forecast", "ORDER", "BELOW_REORDER_POINT")
    assert plan.inputs == {
        "stock_unit": "bag",
        "service_level": "0.950",
        "review_period_days": 7,
        "on_hand": "5.000",
        "count_date": day_of_count().isoformat(),
        "stock_date": today().isoformat(),
        "on_order": "0.000",
        "oldest_open_order": None,
        "on_order_approved": "0.000",
        "open_proposals": [],
        "tier": 1,
        "tier_status": "OK",
        "last_data_date": None,
        "model": "naive",
        "low_confidence": True,
        "supplier": main["supplier"],
        "lead_time_days": 7,
        "moq": "1.000",
        "pack_size": "12.000",
        "pack_unit": "box",
        "unit_cost": "2.5000",
        "horizon_weeks": 2,
    }
    assert plan.numbers == {
        "demand_from": this_monday().isoformat(),
        "demand_to": (this_monday() + timedelta(days=13)).isoformat(),
        "missing_sales_weeks": 0,
        "expected_demand": "20.000",
        "reorder_point": "20.000",
        "position": "5.000",
        "shortage": "15.000",
        "packs": 2,
        "quantity": "24.000",
    }


def test_everything_written_is_audited_in_one_group(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
        make_item("B", stock=None)
    run = generate(world).json()
    with tenant_context(tenant):
        events = AuditEvent.objects.filter(correlation_id=f"proposal-run-{run['id']}")
        by_type = {event.event_type: event for event in events}
        assert {event.actor_id for event in events} == {world.a.users["buyer"].pk}
        line = ProposalLine.objects.get()
        assert by_type["item_plan.created"].payload["statuses"] == {
            "ORDER": 1,
            "INSUFFICIENT_DATA": 1,
        }
        assert by_type["proposal.created"].target_id == str(line.proposal_id)
        assert by_type["proposal.created"].payload["total"] == "60.00"
        assert by_type["proposal_line.created"].payload["lines"] == [
            {"id": line.pk, "item": line.item_id, "quantity": "24.000", "unit_cost": "2.5000"}
        ]
        assert by_type["proposal_run.completed"].payload["reasons"] == {
            "BELOW_REORDER_POINT": 1,
            "STOCK_UNKNOWN": 1,
        }
        assert line.proposal.created_by == world.a.users["buyer"]


def test_a_category_changes_the_service_level_and_the_review_period(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        item = make_item("A")
        PolicySettings.objects.filter(category=None).update(
            service_level="0.800", review_period_days=14
        )
    generate(world)
    with tenant_context(tenant):
        plan = plan_of(item)
        assert (plan.inputs["service_level"], plan.inputs["horizon_weeks"]) == ("0.800", 3)
        assert plan.numbers["reorder_point"] == "30.000"


# ---- every item gets an outcome -----------------------------------------------------------------


def test_an_item_without_an_order_says_why(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    real = forecast_services.stored_result
    with tenant_context(tenant):
        zero = [
            {"week_start": this_monday().isoformat(), "low": "0", "median": "0", "high": "0"}
        ] * 2
        zero[1] = {**zero[0], "week_start": (this_monday() + timedelta(days=7)).isoformat()}
        items = {
            "ENOUGH_STOCK": make_item("1", stock=20),
            "NO_DEMAND_EXPECTED": make_item("2", stock=0, periods=zero, horizon_weeks=2),
            "NO_FORECAST": make_item("3", **TIER_0),
            "DATA_OUTDATED": make_item("11", tier_status="STALE", demoted_from=2),
            "FORECAST_TOO_SHORT": make_item("4", weeks=1),
            "STOCK_UNKNOWN": make_item("5", stock=None),
            "FORECAST_FAILED": make_item("6", status="FAILED", **NOTHING),
            "NO_SUPPLIER": make_item("7", parts=False),
            "NEGATIVE_STOCK": make_item("8", stock=1),
            "CALCULATION_FAILED": make_item("9"),
            "NOT_IN_RUN": Item.objects.create(sku="10", name="new", stock_unit="unit"),
        }
        Sale.objects.create(date=last_full_day(), quantity=2, **at(items["NEGATIVE_STOCK"]))
        broken = items["CALCULATION_FAILED"].pk

    def result(forecast: Forecast) -> Any:
        if forecast.item_id == broken:
            raise ZeroDivisionError(PRIVATE)
        return real(forecast)

    monkeypatch.setattr(forecast_services, "stored_result", result)
    run = generate(world).json()
    plans = {row["item"]: row for row in get(world, "itemplan", run=run["id"])}
    assert {reason: plans[item.pk]["reason"] for reason, item in items.items()} == {
        reason: reason for reason in items
    }
    assert get(world, "proposal") == []
    assert (run["no_order_items"], run["insufficient_items"], run["failed_items"]) == (2, 7, 2)
    for row in plans.values():
        assert (row["numbers"] is None) == (row["status"] != "NO_ORDER")
        assert row["message"] == str(REASON_MESSAGES[row["reason"]])
    assert plans[items["NEGATIVE_STOCK"].pk]["inputs"]["on_hand"] == "-1.000"
    assert len(get(world, "itemplan", status="FAILED")) == 2
    assert len(get(world, "itemplan", ordered="false")) == 11
    assert get(world, "itemplan", ordered="true") == []
    # Failures are alerted, and the log does not quote the client's data.
    with tenant_context(tenant):
        alert = Alert.objects.get(code="proposal_run_partial")
        assert alert.params == {"run": run["id"], "failed": 2, "total": 11}
    assert "ZeroDivisionError" in caplog.text and PRIVATE not in caplog.text


def test_an_item_whose_data_stopped_has_no_plan_until_new_data_arrives(
    world: World, tenant: Tenant
) -> None:
    """From the imported records to the plan. SOLD keeps the sales of the client up to date."""
    make_calibrated(tenant, "SOLD")
    limit = last_full_day() - timedelta(days=35)
    stopped = {
        1: make_history(tenant, "TIER 1", silent=6),
        2: make_calibrated(tenant, "TIER 2", silent=6),
        3: make_calibrated(tenant, "TIER 3", weeks=106, silent=6),
    }
    edge = make_calibrated(tenant, "EDGE", silent=6)
    with tenant_context(tenant):
        count(edge, 20, limit)
    assert start(world).status_code == 202
    generate(world)
    english = {row["item"]: row for row in get(world, "itemplan")}
    spanish = {row["item"]: row for row in get(world, "itemplan", "es")}
    with tenant_context(tenant):
        for tier, item in stopped.items():
            forecast = Forecast.objects.get(item=item)
            assert forecast.demoted_from == tier
            plan = english[item.pk]
            assert (plan["status"], plan["reason"], plan["numbers"]) == (
                "INSUFFICIENT_DATA",
                "DATA_OUTDATED",
                None,
            )
            assert plan["inputs"]["last_data_date"] == str(forecast.last_data_date)
            assert "for too long, so it gets no order plan" in plan["message"]
            assert "no tiene plan de pedido" in spanish[item.pk]["message"]
        # Exactly at the limit the data still counts.
        assert english[edge.pk]["status"] in ("ORDER", "NO_ORDER")

        # A new count or a new sale, and a new forecast run, bring the plan back.
        count(stopped[2], 0, last_full_day())
        Sale.objects.create(date=last_full_day(), quantity=3, **at(stopped[3]))
    assert start(world).status_code == 202
    run = generate(world).json()
    after = {row["item"]: row for row in get(world, "itemplan", run=run["id"])}
    assert after[stopped[1].pk]["reason"] == "DATA_OUTDATED"
    for tier in (2, 3):
        plan = after[stopped[tier].pk]
        assert (plan["inputs"]["tier"], plan["inputs"]["tier_status"]) == (tier, "OK")
        assert plan["status"] in ("ORDER", "NO_ORDER")


def test_every_reason_of_the_engine_is_known_and_every_reason_has_a_text() -> None:
    assert {reason.value for reason in PolicyReason} <= set(Reason.values)
    assert set(REASON_MESSAGES) == set(Reason)


# ---- when it is refused -------------------------------------------------------------------------


def refused(response: Any) -> str:
    assert response.status_code == 409, response.content
    return str(response.json()["code"])


def test_a_forecast_run_gives_proposals_once(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
    assert generate(world).status_code == 201
    assert refused(generate(world)) == "proposals_already_generated"
    with tenant_context(tenant):
        assert (ProposalRun.objects.count(), Proposal.objects.count()) == (1, 1)


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks (PostgreSQL)")
def test_two_requests_at_the_same_moment_propose_once(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    user = member(User.objects.create_user("race@example.com", PASSWORD), tenant, "buyer").user
    with tenant_context(tenant):
        forecast_run(user)
        make_item("A")
    barrier = threading.Barrier(2)

    def together() -> Tenant:
        barrier.wait(20)
        return tenant

    monkeypatch.setattr(services, "get_current_tenant", together)
    results: list[str] = []

    def request() -> None:
        try:
            with tenant_context(tenant):
                results.append(f"{services.generate(user).order_items} ordered")
        except services.AlreadyGenerated:
            results.append("refused")
        finally:
            connection.close()

    threads = [threading.Thread(target=request) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["1 ordered", "refused"]


def test_without_a_usable_forecast_run_nothing_is_proposed(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        # Run on Sunday, the day before this week: its first week to plan for is over.
        forecast_run(world.a.users["buyer"], this_monday() - timedelta(days=2))
        assert refused(generate(world)) == "forecast_run_outdated"
        ForecastRun.objects.update(status="failed", error_code="run_failed")
        assert refused(generate(world)) == "no_forecast_run"
        Location.objects.update(is_default=False)
        forecast_run(world.a.users["buyer"])
    spanish = generate(world, HTTP_ACCEPT_LANGUAGE="es")
    assert refused(spanish) == "no_default_location"


def test_a_supplier_deactivated_meanwhile_stops_the_whole_run(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tenant_context(tenant):
        make_item("A")

    def lock(model: Any, ids: set[int]) -> None:
        Supplier.objects.update(is_active=False)
        lock_active_rows(model, ids)

    monkeypatch.setattr(services, "lock_active_rows", lock)
    assert refused(generate(world)) == "data_changed"
    with tenant_context(tenant):
        assert not ProposalRun.objects.exists() and not ItemPlan.objects.exists()


@pytest.mark.parametrize("role", ["admin", "buyer", "approver", "viewer"])
def test_only_who_may_create_orders_can_generate(world: World, tenant: Tenant, role: str) -> None:
    allowed = role in ("admin", "buyer")
    assert generate(world, role).status_code == (201 if allowed else 403)
    with tenant_context(tenant):
        assert ProposalRun.objects.count() == allowed


def test_every_route_names_its_permission() -> None:
    seen: dict[str, set[str]] = {}
    for route in enumerate_routes("config.urls"):
        if route.name is None or not route.name.startswith("proposals:"):
            continue
        view_class: Any = getattr(route.callback, "cls", None)
        seen[route.name] = set(getattr(route.callback, "actions", {})) - {"head"}
        for method in seen[route.name]:
            view = view_class()
            view.request = RequestFactory().generic(method.upper(), "/")
            view.action = getattr(route.callback, "actions", {})[method]
            needed: list[Any] = [CAN_VIEW if method == "get" else CAN_CREATE_PO]
            if route.name in ("proposals:proposal-approve", "proposals:proposal-reject"):
                needed = [CAN_DECIDE, FreshMfa]
            if route.name == "proposals:proposal-cancel":
                needed = [CAN_CANCEL, FreshMfa]
            if route.name == "proposals:proposal-mark-ordered":
                needed = [CAN_PLACE]
            assert [type(p) for p in view.get_permissions()] == needed
    assert seen == {
        "proposals:proposalrun-list": {"get", "post"},
        "proposals:proposalrun-detail": {"get"},
        "proposals:proposal-list": {"get"},
        "proposals:proposal-detail": {"get"},
        "proposals:proposal-approve": {"post"},
        "proposals:proposal-reject": {"post"},
        "proposals:proposal-cancel": {"post"},
        "proposals:proposal-edit": {"post"},
        "proposals:proposal-mark-ordered": {"post"},
        "proposals:proposal-pdf": {"get"},
        "proposals:proposalline-list": {"get"},
        "proposals:itemplan-list": {"get"},
        "proposals:riskcheck-list": {"get"},
    }


def test_generating_touches_only_the_callers_tenant(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
    api = World.client_for(world.b.users["buyer"])
    assert refused(api.post(reverse("proposals:proposalrun-list"))) == "no_forecast_run"
    generate(world)
    with tenant_context(world.b.tenant):
        assert not ProposalRun.objects.exists() and not ItemPlan.objects.exists()


# ---- the stock ----------------------------------------------------------------------------------


def test_the_stock_is_the_last_count_with_every_later_movement(tenant: Tenant) -> None:
    day = timedelta(days=1)
    with tenant_context(tenant):
        item, never, bare = (
            Item.objects.create(sku=s, name=s, stock_unit="unit") for s in ("A", "NEVER", "BARE")
        )
        count(item, 999, day_of_count() - 30 * day)
        count(item, "50.500")
        count(item, 999, today() + day)  # after the day asked for
        count(bare, 3, day_of_count() - 90 * day)
        for on, quantity in (
            (day_of_count(), 100),
            (day_of_count() + day, 4),
            (today(), "1.250"),
            (today() + day, 9),
        ):
            Sale.objects.create(date=on, quantity=quantity, **at(item))
        StockAdjustment.objects.create(date=today(), delta=-2, reason="damage", **at(item))
        buy(item, 100, day_of_count() - 9 * day, day_of_count())  # already in the count
        buy(item, 10, day_of_count() - 9 * day, day_of_count() + day)
        buy(item, 7, day_of_count() - 9 * day, today() + day)
        buy(item, 6, today())
        buy(item, 100, today() + day)
        elsewhere = Location.objects.create(code="B", name="B")
        Sale.objects.create(date=today(), quantity=40, item=item, location=elsewhere)
        found = read_positions(
            [item.pk, never.pk, bare.pk], location_id=at(item)["location"].pk, as_of=today()
        )
    # 50.5 - 4 - 1.25 - 2 + 10
    assert found[item.pk] == StockPosition(
        Decimal("53.250"), day_of_count(), Decimal("13.000"), day_of_count() - 9 * day
    )
    assert found[never.pk] == StockPosition()
    assert found[bare.pk] == StockPosition(Decimal(3), day_of_count() - 90 * day)


@pytest.mark.parametrize(
    ("counted", "stock_date", "weeks", "needed"),
    [
        (40, 15, 2, "40.000"),  # days before this Monday
        (8, 8, 1, "30.000"),
        (1, 1, 0, "20.000"),
    ],
)
def test_weeks_without_imported_sales_count_unless_the_stock_is_newer(
    world: World, tenant: Tenant, counted: int, stock_date: int, weeks: int, needed: str
) -> None:
    """The forecast starts two weeks before this one, because the sales after that are missing."""
    with tenant_context(tenant):
        item = make_item("A", stock=None, first=this_monday() - timedelta(weeks=2))
        count(item, 5, this_monday() - timedelta(days=counted))
    generate(world)
    with tenant_context(tenant):
        plan, line = plan_of(item), ProposalLine.objects.get()
    expected = this_monday() - timedelta(days=stock_date)
    assert plan.inputs["stock_date"] == expected.isoformat()
    assert (plan.numbers["missing_sales_weeks"], plan.numbers["reorder_point"]) == (weeks, needed)
    assert ("not imported" in line.explanation["en"]) == (weeks > 0)


# ---- the supplier -------------------------------------------------------------------------------


def test_the_cheapest_supplier_gets_the_order_and_then_the_fastest() -> None:
    def offer(pk: int, cost: str, days: int) -> SupplierPart:
        return SupplierPart(pk=pk, unit_cost=Decimal(cost), lead_time_days=days)

    slow, fast, dear = offer(1, "2.00", 9), offer(2, "2.00", 3), offer(3, "2.01", 1)
    assert choose_part([slow, fast, dear]) is fast
    assert choose_part([dear, slow]) is slow
    assert choose_part([offer(5, "1", 1), first := offer(4, "1", 1)]) is first
    assert choose_part([]) is None


def test_an_inactive_supplier_gets_no_order(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        item = make_item("A")
        part(item, "Cheap but closed", unit_cost="0.0100")
        Supplier.objects.filter(name="Cheap but closed").update(is_active=False)
    generate(world)
    assert [p["supplier_name"] for p in get(world, "proposal")] == ["Main"]


# ---- the explanation ----------------------------------------------------------------------------


def test_the_explanation_has_the_stored_numbers_in_both_languages(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        item = make_item("A", tier_status="INCONSISTENT_STOCK")
        SupplierPart.objects.update(moq="1200.500")
        buy(item, "2.500", last_full_day())
    generate(world)
    (english,), (spanish,) = get(world, "proposalline"), get(world, "proposalline", "es")
    assert english["explanation"].startswith("Order 1,212 bags (101 × 12). The forecast expects")
    for text in (
        "a demand of 20 from",
        "(days: 7)",
        "service level of 95%, 20 are needed",
        "There are 5 in stock",
        "2.5 on order, so 12.5 are missing",
        "minimum order of 1,200.5.",
        "contradict each other",
        "Low confidence",
    ):
        assert text in english["explanation"]
    assert spanish["explanation"].startswith("Pedir 1,212 bolsas (101 × 12). El pronóstico espera")
    assert "faltan 12.5" in spanish["explanation"]
    with tenant_context(tenant):
        line = ProposalLine.objects.select_related("plan").get()
        # Made again from the stored plan alone, it is the same text.
        assert (
            explanations.explain(line.plan.source, line.plan.inputs, line.plan.numbers)
            == line.explanation
        )
    assert set(line.explanation) == {"en", "es"}
    for text in line.explanation.values():
        assert "%(" not in text and "None" not in text


def test_a_confident_exact_order_has_no_extra_sentences(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        item = make_item("A", stock=8, model_choice="", tier=2)
    generate(world)
    with tenant_context(tenant):
        text = ProposalLine.objects.get(item=item).explanation["en"]
    assert UNITS["bag"].name(2) in text and text.endswith("so 12 are missing.")


# ---- the manual rule of a tier 0 item (S4-08) ----------------------------------------------------


def make_manual_item(sku: str, *, low: int = 10, high: int = 40, **fields: Any) -> Item:
    """An item at tier 0 with a rule, last seen in the data when it was counted."""
    values = {**TIER_0, "last_data_date": day_of_count(), **fields}
    item = make_item(sku, **values)
    Item.objects.filter(pk=item.pk).update(min_stock=low, max_stock=high)
    return item


def test_a_tier_0_item_with_a_rule_is_proposed_and_labelled(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        ruled, bare = make_manual_item("RULE"), make_item("BARE", **TIER_0)
        buy(ruled, 2, last_full_day())
    run = generate(world).json()
    assert (run["order_items"], run["insufficient_items"]) == (1, 1)
    (line,), (spanish,) = get(world, "proposalline"), get(world, "proposalline", "es")
    plan = line["plan"]
    assert (line["item"], line["quantity"]) == (ruled.pk, "36.000")
    assert (plan["source"], plan["status"], plan["reason"], plan["formula_version"]) == (
        "manual_rule",
        "ORDER",
        "BELOW_MINIMUM",
        "min-max-1",
    )
    assert (plan["inputs"]["min_stock"], plan["inputs"]["max_stock"]) == ("10.000", "40.000")
    assert plan["inputs"]["last_data_date"] == day_of_count().isoformat()
    assert plan["numbers"] == {
        "demand_from": None,
        "demand_to": None,
        "missing_sales_weeks": None,
        "expected_demand": None,
        "reorder_point": None,
        "position": "7.000",
        "shortage": "33.000",
        "packs": 3,
        "quantity": "36.000",
        "above_maximum": "3.000",
    }
    text = line["explanation"]
    assert text.startswith("Order 36 bags (3 × 12). Manual rule: this item does not have enough")
    assert "below the minimum of 10, so the order fills up to the maximum of 40: 33 are" in text
    assert text.endswith("The stock ends above the maximum by 3.")
    assert spanish["explanation"].startswith("Pedir 36 bolsas (3 × 12). Regla manual:")
    with tenant_context(tenant):
        without = plan_of(bare)
        assert (without.source, without.status, without.reason, without.numbers) == (
            "forecast",
            "INSUFFICIENT_DATA",
            "NO_FORECAST",
            {},
        )
        stored = ProposalLine.objects.select_related("plan").get()
        assert set(stored.explanation) == {"en", "es"}
        for language_text in stored.explanation.values():
            assert "%(" not in language_text and "None" not in language_text


def test_a_rule_without_an_order_says_why(world: World, tenant: Tenant) -> None:
    old = last_full_day() - timedelta(days=36)
    with tenant_context(tenant):
        items = {
            "ENOUGH_STOCK": make_manual_item("1", stock=10),
            "STOCK_UNKNOWN": make_manual_item("2", stock=None),
            "NO_SUPPLIER": make_manual_item("3", parts=False),
            "NEGATIVE_STOCK": make_manual_item("4", stock=1),
            "STOCK_OUTDATED": make_manual_item("5", stock=None, last_data_date=old),
        }
        Sale.objects.create(date=last_full_day(), quantity=2, **at(items["NEGATIVE_STOCK"]))
        count(items["STOCK_OUTDATED"], 1, old)
        # An old count is good while sales still arrive, and so is one made after the forecast.
        sold = make_manual_item("6", stock=None, last_data_date=last_full_day())
        count(sold, 1, old)
        recounted = make_manual_item("7", stock=None, last_data_date=old)
        count(recounted, 1, today())
    generate(world)
    plans = {row["item"]: row for row in get(world, "itemplan")}
    assert {reason: plans[item.pk]["reason"] for reason, item in items.items()} == {
        reason: reason for reason in items
    }
    assert {plans[item.pk]["source"] for item in items.values()} == {"manual_rule"}
    for item in (sold, recounted):
        assert plans[item.pk]["status"] == "ORDER"
    # These two reasons speak of the forecast elsewhere, and there is none here.
    enough, outdated = (plans[items[r].pk]["message"] for r in ("ENOUGH_STOCK", "STOCK_OUTDATED"))
    assert "minimum" in enough and "for too long" in outdated


def test_a_rule_is_not_used_once_the_item_has_a_forecast(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        item = make_item("A")
        Item.objects.filter(pk=item.pk).update(min_stock=500, max_stock=900)
    generate(world)
    with tenant_context(tenant):
        plan = plan_of(item)
        assert (plan.source, plan.numbers["quantity"]) == ("forecast", "24.000")


def test_contradicting_stock_records_are_named_in_a_manual_order(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        make_manual_item("A", tier_reasons=["BELOW_MINIMUM", "INCONSISTENT_STOCK"])
    generate(world)
    (line,) = get(world, "proposalline")
    assert "contradict each other" in line["explanation"]


def test_a_manual_plan_that_fails_fails_alone(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    def broken(*args: Any) -> Any:
        raise ZeroDivisionError(PRIVATE)

    with tenant_context(tenant):
        manual = make_manual_item("A")
        make_item("B")
    monkeypatch.setattr(planning, "plan_min_max", broken)
    run = generate(world).json()
    assert (run["order_items"], run["failed_items"]) == (1, 1)
    with tenant_context(tenant):
        assert plan_of(manual).reason == "CALCULATION_FAILED"
    assert "ZeroDivisionError" in caplog.text and PRIVATE not in caplog.text


# ---- what the database refuses ------------------------------------------------------------------


def test_a_plan_never_changes(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
        generate(world)
        plan = ItemPlan.objects.get()
        with pytest.raises(DatabaseError, match="never change"), transaction.atomic():
            ItemPlan.objects.filter(pk=plan.pk).update(numbers={"quantity": "1.000"})


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs the PostgreSQL trigger")
def test_a_line_cannot_point_at_a_deleted_part(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
        generate(world)
        gone = part(Item.objects.create(sku="GONE", name="x", stock_unit="unit"))
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE catalog_supplierpart SET deleted_at = now() WHERE id = %s", [gone.pk]
            )
            with pytest.raises(IntegrityError, match="deleted or missing"), transaction.atomic():
                cursor.execute("UPDATE proposals_proposalline SET supplier_part_id = %s", [gone.pk])


def test_the_responses_have_no_float(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
    generate(world)
    for name in ("proposal", "proposalline", "itemplan"):
        json.loads(json.dumps(get(world, name)), parse_float=pytest.fail)
