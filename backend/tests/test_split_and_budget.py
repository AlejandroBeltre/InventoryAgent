"""S5-06 (FR-E1, FR-E2): split orders, budget caps, and the limits that each tenant sets.

The rules are tested in engine/tests/test_risk.py. These tests are about what counts as an order to
the same supplier and as spending of the month, and about the settings."""

from __future__ import annotations

from collections import deque
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from typing import Any

import pytest
from audit.models import AuditEvent
from catalog.models import Category, Item, Supplier
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from history.models import Sale
from policies.models import RISK_LIMITS, PolicySettings, RiskSettings
from policies.services import DEFAULT_SPLIT_AMOUNTS, load_risk_thresholds
from policies.views import RiskSettingsViewSet
from proposals import risk
from proposals.edits import LineEdit, edit_proposal
from proposals.models import Proposal, ProposalLine, RiskCheck, State
from proposals.spending import _not_recorded, _Purchase, read_spending
from proposals.states import change_state
from tenants.context import tenant_context
from tenants.models import Currency, Tenant

from engine.risk import DEFAULT_THRESHOLDS
from tests.dates import today
from tests.harness import scenarios
from tests.harness.endpoints import REGISTRY
from tests.harness.registry import Endpoint
from tests.harness.world import World
from tests.test_policies import call, code
from tests.test_proposal_states import (
    a_proposal,
    approve_now,
    order_now,
    record_cancellation,
    record_placement,
)
from tests.test_proposals import at, generate, get, make_item, tenant
from tests.test_risk_checks import bought, new_generation, outcomes

__all__ = ["tenant"]  # the fixture
D = Decimal
WEEK = timedelta(days=7)
LIST = "policies:risksettings-list"
DETAIL = "policies:risksettings-detail"


def month() -> date:
    """Its first day."""
    return today().replace(day=1)


def cap(amount: str | None, category: Category | None = None) -> None:
    PolicySettings.objects.update_or_create(
        category=category, defaults={"monthly_budget_cap": amount}
    )


def limit(**limits: Any) -> None:
    RiskSettings.objects.update(**limits)


def order(world: World, *, approve: bool = False) -> Proposal:
    """24 of each item at 2.50 from Main: 60.00 an item."""
    assert generate(world).status_code == 201
    proposal: Proposal = Proposal.objects.latest("pk")
    if approve:
        approve_now(proposal, world.a.users["approver"])
    return proposal


def spent(since: date | None = None) -> dict[tuple[str, bool], Decimal]:
    """{(supplier, waiting): amount}"""
    names = dict(Supplier.objects.values_list("pk", "name"))
    totals: dict[tuple[str, bool], Decimal] = {}
    for row in read_spending(since or month()):
        key = (names[row.supplier_id], row.waiting)
        totals[key] = totals.get(key, D(0)) + row.amount
    return totals


# ---- split orders --------------------------------------------------------------------------------


def test_small_orders_that_pass_the_limit_together_are_flagged(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        limit(split_amount="100.00")
        make_item("A")
        other = Item.objects.create(sku="B", name="b", stock_unit="bag")
        # Another item of the same supplier, on two days: two orders.
        bought(other, "1.0000", quantity=20, ordered=today())
        bought(other, "1.0000", quantity="20.010", ordered=today() - timedelta(days=6), times=1)
        # Not recent, and not from this supplier.
        bought(other, "9.0000", ordered=today() - WEEK)
        bought(other, "9.0000", supplier="Other", ordered=today())
        order(world)
    found = outcomes(world, kind="SPLIT_ORDER")["SPLIT_ORDER"]
    assert (found["status"], found["severity"], found["line"]) == ("FLAGGED", "HIGH", None)
    numbers = {name: value for name, value in found["numbers"].items() if value is not None}
    assert numbers == {
        "days": 7,
        "limit": "100.00",
        "order_total": "60.00",
        "other_orders": 2,
        "total": "100.01",
    }
    assert found["message"] == (
        "Possible split order: other recent or open orders to this supplier: 2. Together with this "
        "one of 60 they come to 100.01, above the limit of 100 for 7 days."
    )
    spanish = outcomes(world, "es", kind="SPLIT_ORDER")["SPLIT_ORDER"]["message"]
    assert spanish.startswith("Posible pedido dividido: ") and "suman 100.01" in spanish


@pytest.mark.parametrize(("days", "reason"), [(1, "NO_OTHER_ORDERS"), (4, "ORDERS_WITHIN_LIMIT")])
def test_the_days_of_the_split_check_are_a_setting(
    world: World, tenant: Tenant, days: int, reason: str
) -> None:
    with tenant_context(tenant):
        limit(split_amount="1000.00", split_days=days)
        bought(make_item("A", stock=0), ordered=today() - timedelta(days=3), quantity=1)
        order(world)
    assert outcomes(world)["SPLIT_ORDER"]["reason"] == reason


@pytest.mark.parametrize("currency", Currency.values)
def test_the_default_limit_fits_the_currency(world: World, tenant: Tenant, currency: str) -> None:
    Tenant.objects.filter(pk=tenant.pk).update(currency_code=currency)
    with tenant_context(tenant):
        bought(make_item("A", stock=0), ordered=today(), quantity=1)
        order(world)
    numbers = outcomes(world)["SPLIT_ORDER"]["numbers"]
    assert numbers["limit"] == str(DEFAULT_SPLIT_AMOUNTS[currency])


def test_a_split_across_approved_and_waiting_orders_is_seen(world: World, tenant: Tenant) -> None:
    """An edit runs the checks again, with the orders that exist then."""
    with tenant_context(tenant):
        limit(split_amount="119.99")
        make_item("A")
        first = order(world, approve=True)
        supplier = first.supplier
        make_item("B").supplier_parts.update(supplier=supplier)
        Item.objects.filter(sku="A").update(is_active=False)
        second = new_generation(world)
        assert RiskCheck.objects.get(proposal=second, kind="SPLIT_ORDER").severity == "HIGH"
        # The edit voids the approval of the first, and the second still waits: both are open.
        line = ProposalLine.objects.get(proposal=first)
        first = edit_proposal(
            first.pk, actor=world.a.users["buyer"], lines={line.pk: LineEdit(quantity=D(23))}
        )
        found = RiskCheck.objects.get(proposal=first, revision=2, kind="SPLIT_ORDER")
        assert (found.reason, found.numbers["other_orders"]) == ("ORDERS_WITHIN_LIMIT", 1)
        assert found.numbers["total"] == "117.50"


# ---- what counts as spending ---------------------------------------------------------------------


def test_purchases_of_the_month_count_whatever_their_date_after_it(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        item = Item.objects.create(sku="A", name="a", stock_unit="bag")
        bought(item, "1.0050", quantity=1, ordered=month())  # to the cent, half up
        bought(item, "2.0000", quantity=1, ordered=month() - timedelta(days=1))
        bought(item, "4.0000", quantity=1, ordered=today() + timedelta(days=400))  # a wrong date
        assert spent() == {("Main", False): D("5.01")}


@pytest.mark.parametrize(
    ("moves", "expected"),
    [
        ([], {("Main", True): D(60)}),
        (["approved"], {("Main", False): D(60)}),
        (["approved", "ordered"], {("Main", False): D(60)}),
        (["rejected"], {}),
        (["expired"], {}),
        (["cancelled"], {}),
        (["approved", "cancelled"], {}),
        (["approved", "ordered", "cancelled"], {}),
    ],
)
def test_which_proposals_count(
    world: World, tenant: Tenant, moves: list[str], expected: dict[Any, Decimal]
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world, State(moves[0]) if moves else State.PROPOSED)
        for state in moves[1:]:
            if state == "cancelled":
                record_cancellation(proposal, world.a.users["buyer"])
            if state == "ordered":
                record_placement(proposal, world.a.users["buyer"])
            change_state(
                proposal.pk, State(state), actor=world.a.users["buyer"], details={"reason": "x"}
            )
        assert spent() == expected
        # In a later month an ordered one is over. One that was never ordered is still open.
        later = spent(today() + timedelta(days=60))
        assert later == ({} if moves[-1:] == ["ordered"] else expected)


@pytest.mark.parametrize(
    ("purchases", "total"),
    [
        ([], "60"),
        ([("2.5000", 24, 0)], "60"),  # recorded in full: once, not twice
        ([("2.5000", 24, 1)], "60"),  # the local day can be one before the day in UTC
        ([("2.5000", 24, 2)], "120"),  # bought before the approval, so another order
        ([("2.5000", 14, 0), ("2.5000", 10, 0)], "60"),  # in two parts
        ([("0.0100", 1, 0)], "60"),  # a token purchase does not hide the order
        ([("3.0000", 24, 0)], "72"),  # it cost more than approved
    ],
)
def test_a_recorded_order_counts_once(
    world: World, tenant: Tenant, purchases: list[tuple[str, int, int]], total: str
) -> None:
    with tenant_context(tenant):
        item = make_item("A")
        order(world, approve=True)
        for cost, quantity, days_before in purchases:
            bought(item, cost, quantity=quantity, ordered=today() - timedelta(days=days_before))
        bought(item, "0.0000", quantity=5, ordered=today())  # a free one covers nothing
        since = today() - timedelta(days=5)
        assert sum(row.amount for row in read_spending(since)) == D(total)


def test_each_purchase_records_one_approval() -> None:
    """The oldest first, and only purchases from its own day on."""
    day = date(2026, 1, 10)
    rows = [
        _Purchase(1, None, amount, on, left=amount, day=on)
        for on, amount in ((day, D(50)), (day + WEEK, D(70)), (day + 2 * WEEK, D(5)))
    ]
    purchases = deque(rows)
    assert _not_recorded(D(100), purchases, day) == 0
    assert _not_recorded(D(100), purchases, day + 2 * WEEK) == 95
    assert not purchases

    # Security review F8: counted on the day of the approval, and still too early for the next one.
    early = _Purchase(1, None, D(80), day, left=D(80), day=day)
    purchases = deque([early])
    assert _not_recorded(D(50), purchases, day + timedelta(days=1)) == 0
    assert (early.day, early.ordered) == (day + timedelta(days=1), day)
    assert _not_recorded(D(50), purchases, day + timedelta(days=2)) == 50


def move_times(proposal: Proposal, **times: datetime) -> None:
    """The database refuses it otherwise."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        for name, value in times.items():
            cursor.execute(
                f"UPDATE proposals_proposal SET {name} = %s WHERE id = %s",  # noqa: S608
                [value, proposal.pk],
            )
        cursor.execute("SET LOCAL session_replication_role = origin")


POSTGRES = pytest.mark.skipif(connection.vendor != "postgresql", reason="needs PostgreSQL")


@POSTGRES
def test_an_order_counts_on_the_day_it_was_ordered_not_approved(
    world: World, tenant: Tenant
) -> None:
    """Security review F1. The approval is from an earlier month."""
    approver = world.a.users["approver"]
    now = timezone.now()
    with tenant_context(tenant):
        item = make_item("A")
        first = order(world, approve=True)
        order_now(first, approver)
        move_times(first, approved_at=now - timedelta(days=40))
        assert spent() == {("Main", False): D(60)}
        assert risk._item_facts(Proposal(pk=first.pk + 1), [item.pk], today(), DEFAULT_THRESHOLDS)[
            item.pk
        ].orders == [(first.supplier_id, today(), D(24), False)]

        # Its purchase is recorded: that is not the record of a newer approval.
        bought(item, quantity=24, ordered=today())
        assert spent() == {("Main", False): D(60)}
        Sale.objects.create(date=today(), quantity=25, **at(item))
        second = new_generation(world)
        assert second != first
        approve_now(second, approver)
        line = ProposalLine.objects.get(proposal=second)
        assert spent() == {("Main", False): D(60) + line.amount}
        # Also when the first was ordered before the days that count.
        move_times(first, state_changed_at=now - timedelta(days=35))
        assert spent() == {("Main", False): D(60) + line.amount}


def test_an_order_on_the_first_day_does_not_fall_between_two_months(
    world: World, tenant: Tenant
) -> None:
    """Security review F6: its purchase has the local day, which is the last of the month before."""
    with tenant_context(tenant):
        item = make_item("A")
        order(world, approve=True)
        bought(item, quantity=24, ordered=today() - timedelta(days=1))
        assert spent(today()) == {("Main", False): D(60)}


def test_an_edit_waits_for_the_other_edits_of_the_tenant(world: World, tenant: Tenant) -> None:
    """Security review F3: otherwise two at once pass a cap together and neither check sees it."""
    with tenant_context(tenant):
        make_item("A")
        proposal = order(world)
        line = ProposalLine.objects.get()
        with CaptureQueriesContext(connection) as queries:
            edit_proposal(
                proposal.pk,
                actor=world.a.users["buyer"],
                lines={line.pk: LineEdit(quantity=D(36))},
            )
    tables = [
        query["sql"].split('FROM "')[1].split('"')[0]
        for query in queries
        if " FOR NO KEY UPDATE" in query["sql"]
    ]
    if connection.vendor == "postgresql":
        assert tables[:2] == ["tenants_tenant", "proposals_proposal"]


def test_the_orders_are_read_at_one_moment(world: World, tenant: Tenant) -> None:
    """Security review F2: a proposal approved between two queries would be in neither."""
    with tenant_context(tenant):
        make_item("A")
        order(world)
        with CaptureQueriesContext(connection) as queries:
            read_spending(month())
    # The other query, of the cancelled orders, counts none.
    found = [q["sql"] for q in queries if "proposals_proposal" in q["sql"]]
    assert len([sql for sql in found if "proposals_cancellation" not in sql]) == 1


def test_only_a_waiting_proposal_can_be_checked(world: World, tenant: Tenant) -> None:
    """Security review F5: any other would have no spending of its own and pass."""
    with tenant_context(tenant):
        make_item("A")
        proposal = order(world, approve=True)
        facts = risk._read_facts([proposal], today(), 7)
        checks = risk._order_checks(proposal, facts, DEFAULT_THRESHOLDS)
    assert [(check.kind, check.status) for check in checks[1:]] == [
        ("SPLIT_ORDER", "FAILED"),
        ("BUDGET_CAP", "FAILED"),
    ]


# ---- budget caps ---------------------------------------------------------------------------------


def test_orders_that_exceed_the_cap_only_together_are_all_flagged(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        cap("119.99")
        make_item("A")
        make_item("B").supplier_parts.update(supplier=Supplier.objects.create(name="Other"))
        generate(world)
    rows = get(world, "riskcheck", kind="BUDGET_CAP")
    assert [(row["reason"], row["severity"]) for row in rows] == [("BUDGET_EXCEEDED", "HIGH")] * 2
    assert rows[0]["numbers"]["month"] == month().isoformat()
    assert rows[0]["numbers"]["budgets"] == [
        {
            "category": None,
            "cap": "119.99",
            "order": "60.00",
            "committed": "0",
            "waiting": "60.00",
            "total": "120.00",
        }
    ]
    assert rows[0]["message"].startswith(
        "This order exceeds the monthly budget (whole organisation: 120 of 119.99)."
    )
    assert {row["risk_severity"] for row in get(world, "proposal")} == {"HIGH"}


def test_a_category_cap_covers_its_items_and_the_tenants_cap_everything(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        food, tools, idle = (Category.objects.create(name=n) for n in ("Food 100%s", "T", "I"))
        cap("500.00")
        cap("99.99", food)
        cap("60.00", tools)
        cap("1.00", idle)  # nothing of it is ordered
        first, second, _third = make_item("A"), make_item("B"), make_item("C")
        Item.objects.filter(pk=first.pk).update(category=food)
        Item.objects.filter(pk=second.pk).update(category=tools)
        fresh = Item.objects.create(sku="D", name="d", stock_unit="bag", category=food)
        bought(fresh, "40.0000", quantity=1, ordered=today())
        order(world)
    found = outcomes(world, kind="BUDGET_CAP")["BUDGET_CAP"]
    amounts = [
        (b["category"], b["order"], b["committed"], b["total"]) for b in found["numbers"]["budgets"]
    ]
    assert amounts == [
        (None, "180.00", "40.00", "220.00"),
        ("Food 100%s", "60.00", "40.00", "100.00"),
        ("T", "60.00", "0", "60.00"),
    ]
    assert found["severity"] == "HIGH"
    assert "(category Food 100%s: 100 of 99.99)" in found["message"]
    with tenant_context(tenant):
        cap("100.00", food)
        checks = risk._order_checks(
            Proposal.objects.get(),
            risk._read_facts([Proposal.objects.get()], today(), 7),
            DEFAULT_THRESHOLDS,
        )
        assert checks[2].reason == "WITHIN_BUDGET"


def test_another_tenants_orders_and_caps_are_never_facts(world: World, tenant: Tenant) -> None:
    with tenant_context(world.b.tenant):
        cap("0.01")
        limit(split_amount="0.01")
        theirs = Item.objects.create(sku="A", name="a", stock_unit="bag")
        bought(theirs, "999.0000", ordered=today())
    with tenant_context(tenant):
        cap("60.00")
        limit(split_amount="60.00")
        make_item("A")
        order(world)
    checks = outcomes(world)
    assert checks["BUDGET_CAP"]["reason"] == "WITHIN_BUDGET"
    assert checks["SPLIT_ORDER"]["reason"] == "NO_OTHER_ORDERS"


def test_the_number_of_queries_does_not_grow_with_the_proposals(
    world: World, tenant: Tenant, django_assert_max_num_queries: Any
) -> None:
    with tenant_context(tenant):
        for name in "ABCDE":
            make_item(name).supplier_parts.update(supplier=Supplier.objects.create(name=name))
        generate(world)
        proposals = list(Proposal.objects.all())
        with django_assert_max_num_queries(8):
            facts = risk._read_facts(proposals, today(), 7)
            for proposal in proposals:
                risk._order_checks(proposal, facts, DEFAULT_THRESHOLDS)


# ---- the settings --------------------------------------------------------------------------------


@pytest.fixture
def row(world: World) -> RiskSettings:
    with tenant_context(world.a.tenant):
        settings: RiskSettings = RiskSettings.objects.get()
        return settings


def patch(world: World, row: RiskSettings, role: str = "admin", **body: Any) -> Any:
    return call(world, "patch", reverse(DETAIL, kwargs={"pk": row.pk}), body, role)


def test_every_limit_is_a_setting_with_a_default(world: World, row: RiskSettings) -> None:
    assert set(RISK_LIMITS) == set(DEFAULT_THRESHOLDS.__dataclass_fields__)
    body = patch(world, row, price_above_high="40.0", split_amount="250.00").json()
    assert {name: body[name] for name in RISK_LIMITS if body[name] is not None} == {
        "price_above_high": "40.0",
        "split_amount": "250.00",
    }
    assert body["effective"] == {
        "price_history_days": 365,
        "price_min_purchases": 3,
        "price_above_medium": "10.0",
        "price_above_high": "40.0",
        "price_below_medium": "30.0",
        "quantity_medium": "1.50",
        "quantity_high": "3.00",
        "duplicate_days": 7,
        "duplicate_tolerance": "10.0",
        "split_days": 7,
        "split_amount": "250.00",
    }
    assert patch(world, row, split_amount=None).json()["effective"]["split_amount"] is None
    Tenant.objects.filter(pk=world.a.tenant.pk).update(currency_code="USD")
    (listed,) = call(world, "get", reverse(LIST), role="viewer").json()["results"]
    assert listed["effective"]["split_amount"] == "10000.00"


def test_the_checks_use_the_limits_of_the_tenant(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        limit(
            price_above_medium=100,
            price_above_high=200,
            price_min_purchases=1,
            price_history_days=30,
            duplicate_days=30,
            quantity_medium="1.20",
        )
        item = make_item("A")
        bought(item, "1.5000", ordered=today() - timedelta(days=29))
        bought(item, "0.1000", ordered=today() - timedelta(days=30))
        order(world)
        assert load_risk_thresholds(None).price_above_high == 200
    checks = outcomes(world)
    assert checks["UNIT_PRICE"]["reason"] == "PRICE_IN_RANGE"
    assert checks["UNIT_PRICE"]["numbers"]["purchases"] == 1
    assert checks["DUPLICATE"]["severity"] == "HIGH"
    assert checks["QUANTITY"]["severity"] == "MEDIUM"


@pytest.mark.parametrize("role", ["buyer", "approver", "viewer"])
def test_only_an_admin_changes_a_limit(world: World, row: RiskSettings, role: str) -> None:
    assert patch(world, row, role, split_days=90).status_code == 403
    url = reverse(DETAIL, kwargs={"pk": row.pk})
    assert call(world, "put", url, {}, role).status_code == 403
    assert call(world, "post", reverse(LIST), {}).status_code == 405
    assert call(world, "delete", url).status_code == 405


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"split_days": 0}, "min_value"),
        ({"split_days": 91}, "max_value"),
        ({"split_days": "7"}, "invalid"),
        ({"split_amount": "0"}, "min_value"),
        ({"split_amount": 10.5}, "float_not_allowed"),
        ({"split_amount": "1.001"}, "max_decimal_places"),
        ({"price_above_high": "1000.1"}, "max_value"),
        ({"price_below_medium": "100.1"}, "max_value"),
        ({"quantity_high": "0.99"}, "min_value"),
        ({"other": 1}, "unknown_field"),
        # Against the default of the other one.
        ({"price_above_medium": "25.1"}, "limits_order"),
        ({"quantity_high": "1.49"}, "limits_order"),
        ({"quantity_medium": "5.00", "quantity_high": "4.00"}, "limits_order"),
    ],
)
def test_a_bad_limit_is_refused_and_not_audited(
    world: World, row: RiskSettings, body: dict[str, Any], expected: str
) -> None:
    answer = patch(world, row, **body)
    assert {code(answer, field) for field in body} == {expected}
    with tenant_context(world.a.tenant):
        assert not AuditEvent.objects.exists()


def test_going_back_to_a_default_that_does_not_fit_is_refused(
    world: World, row: RiskSettings
) -> None:
    assert patch(world, row, quantity_medium="5", quantity_high="6").status_code == 200
    assert code(patch(world, row, quantity_high=None), "quantity_high") == "limits_order"
    assert patch(world, row, quantity_medium=None, quantity_high=None).status_code == 200


def test_a_change_of_a_limit_is_audited_once(world: World, row: RiskSettings) -> None:
    patch(world, row, split_amount="250", split_days=14)
    patch(world, row, split_amount="250.00")  # no change
    with tenant_context(world.a.tenant):
        event = AuditEvent.objects.get()
        assert (event.event_type, event.target_id) == ("risksettings.updated", str(row.pk))
        assert event.actor_id == world.a.users["admin"].pk
        assert event.payload["changes"] == {
            "split_amount": {"old": None, "new": "250.00"},
            "split_days": {"old": None, "new": 14},
        }


def test_the_database_refuses_bad_limits_too(world: World, row: RiskSettings) -> None:
    with tenant_context(world.a.tenant):
        for change in (
            {"split_days": 0},
            {"split_amount": 0},
            {"price_above_medium": 30, "price_above_high": 20},
            {"quantity_medium": 3, "quantity_high": 2},
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                RiskSettings.objects.update(**change)
        with pytest.raises(IntegrityError), transaction.atomic():
            RiskSettings.objects.create()


def test_the_backfill_gives_each_tenant_its_row(world: World) -> None:
    with tenant_context(world.a.tenant):
        RiskSettings.objects.all().delete()
    (name,) = {
        key[1]
        for key in MigrationLoader(connection).graph.nodes
        if key[0] == "policies" and key[1].endswith("_risk_settings")
    }
    migration = import_module(f"policies.migrations.{name}")
    apps = MigrationLoader(connection).project_state(("policies", name)).apps
    migration.backfill(apps, None)
    migration.backfill(apps, None)
    for each in (world.a.tenant, world.b.tenant):
        with tenant_context(each):
            assert RiskSettings.objects.count() == 1


# ---- the cross-tenant harness on a route with one row per tenant ---------------------------------


def _differential(world: World, endpoint: Endpoint) -> None:
    theirs = scenarios.seed(endpoint, world.b.tenant)
    scenarios.assert_list_independent_of_victim(
        endpoint,
        World.client_for(world.a.users["admin"]),
        world.b.tenant,
        theirs,
        reverse(LIST),
        "meta",
        victim_client=World.client_for(world.b.users["admin"]),
        expect_ok=True,
    )


def _endpoint() -> Endpoint:
    (endpoint,) = (e for e in REGISTRY.endpoints if e.url_name == LIST)
    return endpoint


def test_the_harness_sees_a_leak_of_the_only_row(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _differential(world, _endpoint())
    listed = RiskSettingsViewSet.list

    def leaking(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        response = listed(self, request, *args, **kwargs)
        rows = RiskSettings.objects.all_tenants()
        response["X-Days"] = str(sum(row.split_days or 0 for row in rows))
        return response

    monkeypatch.setattr(RiskSettingsViewSet, "list", leaking)
    with pytest.raises(AssertionError, match="differential leak"):
        _differential(world, _endpoint())


def test_the_harness_refuses_a_change_that_nobody_sees(world: World) -> None:
    unseen = replace(_endpoint(), change_only_row=lambda row: None)
    with pytest.raises(AssertionError, match="does not show what"):
        _differential(world, unseen)
