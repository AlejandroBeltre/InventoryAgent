"""S5-05 (FR-E1): every proposal has the outcome of its risk checks, with severity and numbers.

The rules and their limits are tested in engine/tests/test_risk.py. These tests are about which
facts reach them and how the outcome is stored and read."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from alerts.models import Alert
from audit.models import AuditEvent
from catalog.models import Item, Supplier
from django.db import DatabaseError, IntegrityError, transaction
from history.models import Purchase, Sale
from policies.models import PolicySettings
from proposals import risk, services
from proposals.messages import RISK_MESSAGES
from proposals.models import Proposal, ProposalLine, ProposalRun, RiskCheck, State
from proposals.states import change_state
from tenants.context import tenant_context
from tenants.models import Tenant

from engine.risk import DEFAULT_THRESHOLDS, RULES_VERSION, RiskReason
from tests.dates import today
from tests.harness.world import World
from tests.test_proposal_states import (
    approve_now,
    order_now,
    record_cancellation,
    record_placement,
    record_rejection,
)
from tests.test_proposals import (
    PRIVATE,
    add_forecast,
    at,
    forecast_run,
    generate,
    get,
    make_item,
    make_manual_item,
    tenant,
)

__all__ = ["tenant"]  # the fixture


def old() -> date:
    return today() - timedelta(days=100)


def bought(
    item: Item,
    cost: str = "2.5000",
    *,
    supplier: str = "Main",
    ordered: date | None = None,
    quantity: Any = 24,
    times: int = 1,
) -> None:
    """Purchases that were received at once, long before the last count unless `ordered` says so."""
    ordered = ordered or old()
    for _ in range(times):
        Purchase.objects.create(
            supplier=Supplier.objects.get_or_create(name=supplier)[0],
            ordered_date=ordered,
            received_date=ordered,
            quantity=quantity,
            unit_cost=cost,
            **at(item),
        )


def outcomes(world: World, language: str = "en", **params: Any) -> dict[str, dict[str, Any]]:
    """The checks by kind, of a tenant with one ordered item."""
    rows = get(world, "riskcheck", language, **params)
    by_kind = {row["kind"]: row for row in rows}
    assert len(by_kind) == len(rows)
    return by_kind


def test_an_ordinary_order_passes_every_check(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        item = make_item("A")
        bought(item, times=3)
    assert generate(world).status_code == 201
    (proposal,), (line,) = get(world, "proposal"), get(world, "proposalline")
    checks = outcomes(world, proposal=proposal["id"])
    assert {kind: (row["status"], row["reason"]) for kind, row in checks.items()} == {
        "NEW_SUPPLIER": ("PASSED", "SUPPLIER_KNOWN"),
        "UNIT_PRICE": ("PASSED", "PRICE_IN_RANGE"),
        "QUANTITY": ("PASSED", "QUANTITY_IN_RANGE"),
        "DUPLICATE": ("PASSED", "NO_DUPLICATE"),
        "SPLIT_ORDER": ("PASSED", "NO_OTHER_ORDERS"),
        "BUDGET_CAP": ("PASSED", "NO_BUDGET_CAP"),
    }
    assert {row["severity"] for row in checks.values()} == {None}
    assert risk_of(proposal) == (None, 0, 0)
    assert {row["rules_version"] for row in checks.values()} == {RULES_VERSION}
    assert (checks["NEW_SUPPLIER"]["line"], checks["NEW_SUPPLIER"]["item_sku"]) == (None, None)
    assert (checks["QUANTITY"]["line"], checks["QUANTITY"]["item_sku"]) == (line["id"], "A")
    # 5 in stock and 24 ordered, for a need of 20.
    numbers = checks["QUANTITY"]["numbers"]
    assert (numbers["stock_after"], numbers["needed"], numbers["times_needed"]) == (
        "29.000",
        "20.000",
        "1.45",
    )
    assert numbers["unit_cost"] is None


def test_a_suspicious_order_is_flagged_with_its_numbers_in_words(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        item = make_item("A", stock=0)
        bought(item, "1.0000", supplier="Other", times=3)
        # Dated in the future by mistake: it is not stock on order, nor a past purchase from Main.
        Purchase.objects.create(
            supplier=Supplier.objects.get(name="Main"),
            ordered_date=today() + timedelta(days=1),
            quantity=24,
            unit_cost="0",
            **at(item),
        )
        item.supplier_parts.update(moq=61)
    generate(world)
    checks = outcomes(world)
    assert {kind: (row["reason"], row["severity"]) for kind, row in checks.items()} == {
        "NEW_SUPPLIER": ("SUPPLIER_NEW", "HIGH"),
        "UNIT_PRICE": ("PRICE_ABOVE_HISTORY", "HIGH"),
        "QUANTITY": ("QUANTITY_ABOVE_FORECAST", "HIGH"),
        "DUPLICATE": ("ITEM_ORDERED_RECENTLY", "MEDIUM"),
        # The tenant has no currency, so there is no default limit.
        "SPLIT_ORDER": ("ORDER_LIMIT_UNKNOWN", "MEDIUM"),
        "BUDGET_CAP": ("NO_BUDGET_CAP", None),
    }
    assert checks["UNIT_PRICE"]["message"] == (
        "The unit cost of 2.5 is 150% above the typical 1 (purchases in the last 365 days: 3)."
    )
    assert checks["QUANTITY"]["message"] == (
        "With this order of 72 the stock is 72, which is 3.6 times the 20 that the forecast needs."
    )
    assert "with another quantity" in checks["DUPLICATE"]["message"]
    spanish = outcomes(world, "es")
    assert spanish["UNIT_PRICE"]["message"].startswith("El costo unitario de 2.5 está un 150%")
    assert spanish["NEW_SUPPLIER"]["message"].startswith("Este es el primer pedido")
    assert set(outcomes(world, severity="HIGH")) == {"NEW_SUPPLIER", "UNIT_PRICE", "QUANTITY"}
    assert risk_of(get(world, "proposal")[0]) == ("HIGH", 3, 2)


def risk_of(proposal: dict[str, Any]) -> tuple[str | None, int, int]:
    return proposal["risk_severity"], proposal["high_risk_checks"], proposal["medium_risk_checks"]


def test_the_risk_of_a_proposal_does_not_change_its_other_sums(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        first, second = make_item("A"), make_item("B")
        bought(first, times=3)
        bought(second, times=2)
    generate(world)
    (proposal,) = get(world, "proposal")
    assert (proposal["line_count"], proposal["total"]) == (2, "120.00")
    assert risk_of(proposal) == ("MEDIUM", 0, 1)
    assert proposal["unchecked_risk_checks"] == 1


def test_a_check_without_its_data_says_so(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_manual_item("A")
        assert not Purchase.objects.exists()
    generate(world)
    checks = outcomes(world, status="INSUFFICIENT_DATA")
    assert {kind: (row["reason"], row["severity"]) for kind, row in checks.items()} == {
        "NEW_SUPPLIER": ("NO_PURCHASE_HISTORY", "MEDIUM"),
        "UNIT_PRICE": ("PRICE_HISTORY_SHORT", "MEDIUM"),
        "QUANTITY": ("NO_FORECAST", "MEDIUM"),
    }
    assert outcomes(world, kind="DUPLICATE")["DUPLICATE"]["status"] == "PASSED"
    (proposal,) = get(world, "proposal")
    assert risk_of(proposal) == ("MEDIUM", 0, 3)
    assert proposal["unchecked_risk_checks"] == 3


def test_which_purchases_are_the_price_history(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        item, other = make_item("A"), Item.objects.create(sku="B", name="b", stock_unit="unit")
        first_day = today() - timedelta(days=364)
        bought(item, "2.0000", ordered=first_day)
        bought(item, "3.0000", supplier="Other")
        bought(item, "9.0000", ordered=first_day - timedelta(days=1))  # too old
        bought(item, "0")  # free
        bought(other, "9.0000")
    generate(world)
    numbers = outcomes(world)["UNIT_PRICE"]["numbers"]
    assert (numbers["purchases"], numbers["typical_cost"]) == (2, "2.5000")


def new_generation(world: World) -> Proposal:
    """The next proposal of the same week, from another forecast of the same items."""
    forecast_run(world.a.users["buyer"])
    for item in Item.objects.filter(is_active=True):
        add_forecast(item)
    assert generate(world).status_code == 201
    latest: Proposal = Proposal.objects.latest("pk")
    return latest


@pytest.mark.parametrize(
    ("moves", "reason"),
    [
        (["approved"], "SAME_ORDER_AGAIN"),
        (["approved", "ordered"], "SAME_ORDER_AGAIN"),
        ([], "NO_DUPLICATE"),  # the new generation cancels it
        (["rejected"], "NO_DUPLICATE"),
        (["expired"], "NO_DUPLICATE"),
        (["approved", "cancelled"], "NO_DUPLICATE"),
        (["approved", "ordered", "cancelled"], "NO_DUPLICATE"),
    ],
)
def test_only_an_earlier_proposal_with_an_approval_is_a_duplicate(
    world: World, tenant: Tenant, moves: list[str], reason: str
) -> None:
    with tenant_context(tenant):
        item = make_item("A")
        with pytest.MonkeyPatch.context() as patch:
            if "expired" in moves:
                patch.setattr(services, "expires_at_of_new", lambda now: now)
            generate(world)
        first = Proposal.objects.get()
        for state in moves:
            if state == "approved":
                approve_now(first, world.a.users["approver"])
            else:
                if state == "cancelled":
                    record_cancellation(first, world.a.users["approver"])
                if state == "ordered":
                    record_placement(first, world.a.users["approver"])
                if state == "rejected":
                    record_rejection(first, world.a.users["approver"])
                change_state(
                    first.pk, State(state), actor=world.a.users["approver"], details={"reason": "x"}
                )
        # Generated long ago: only the day of the approval counts.
        ProposalRun.objects.update(as_of=old())
        # So much is sold that the same quantity is needed again, although the first is on order.
        Sale.objects.create(date=today(), quantity=5, **at(item))
        item.supplier_parts.update(moq=24)
        PolicySettings.objects.filter(category=None).update(review_period_days=21)
        second = new_generation(world)
    found = outcomes(world, proposal=second.pk)["DUPLICATE"]
    assert found["reason"] == reason
    if reason == "SAME_ORDER_AGAIN":
        assert found["numbers"]["other_quantity"] == "24.000"
        assert found["numbers"]["other_date"] == today().isoformat()
    assert outcomes(world, proposal=first.pk)["DUPLICATE"]["reason"] == "NO_DUPLICATE"


def test_an_approved_order_stays_a_fact_until_it_is_ordered(world: World, tenant: Tenant) -> None:
    later = today() + timedelta(days=30)
    with tenant_context(tenant):
        item = make_item("A")
        generate(world)
        first = Proposal.objects.get()
        second = Proposal(pk=first.pk + 1)

        def orders() -> list[Any]:
            return risk._item_facts(second, [item.pk], later, DEFAULT_THRESHOLDS)[item.pk].orders

        approver = world.a.users["approver"]
        assert orders() == []
        approve_now(first, approver)
        assert orders() == [(first.supplier_id, today(), Decimal(24), True)]
        order_now(first, approver)
        assert orders() == []


@pytest.mark.parametrize("missing", ["all", "NEW_SUPPLIER", "DUPLICATE"])
def test_a_proposal_with_a_missing_check_is_high_risk(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """Such as one made before the checks existed. It must not look like one that passed."""
    save = risk._save

    def save_some(proposal: Proposal, checks: Any, user: Any) -> None:
        kept = [check for check in checks if missing not in ("all", check.kind)]
        save(proposal, kept, user)

    monkeypatch.setattr(risk, "_save", save_some)
    with tenant_context(tenant):
        bought(make_item("A"), times=3)
    generate(world)
    (proposal,) = get(world, "proposal")
    assert risk_of(proposal) == ("HIGH", 0, 0)
    assert proposal["risk_checked"] is False


def test_a_forecast_plan_without_its_need_is_a_failed_check(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a manual rule has no forecast."""
    checks_of_line = risk._checks_of_line

    def without_need(proposal: Any, line: ProposalLine, *facts: Any) -> Any:
        del line.plan.numbers["reorder_point"]
        return checks_of_line(proposal, line, *facts)

    monkeypatch.setattr(risk, "_checks_of_line", without_need)
    with tenant_context(tenant):
        make_item("A")
    generate(world)
    found = outcomes(world)["QUANTITY"]
    assert (found["status"], found["severity"]) == ("FAILED", "HIGH")


def test_another_tenants_purchases_and_proposals_are_never_facts(
    world: World, tenant: Tenant
) -> None:
    """Only the ids are the same: a purchase of tenant B is not history of tenant A."""
    with tenant_context(world.b.tenant):
        theirs = Item.objects.create(sku="A", name="name A", stock_unit="bag")
        bought(theirs, "0.0100", times=3)
        bought(theirs, "0.0100", ordered=today())
    with tenant_context(tenant):
        make_item("A")
        assert not Purchase.objects.exists()
    generate(world)
    checks = outcomes(world)
    assert checks["NEW_SUPPLIER"]["reason"] == "NO_PURCHASE_HISTORY"
    assert checks["UNIT_PRICE"]["numbers"]["purchases"] == 0
    assert checks["DUPLICATE"]["numbers"]["recent_orders"] == 0
    with tenant_context(world.b.tenant):
        assert not RiskCheck.objects.exists()


def test_a_check_that_crashes_is_high_risk_and_alerted(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    def broken(*args: Any) -> Any:
        raise ZeroDivisionError(PRIVATE)

    monkeypatch.setattr(risk, "check_unit_price", broken)
    with tenant_context(tenant):
        bought(make_item("A"), times=3)
    run = generate(world).json()
    checks = outcomes(world)
    failed = checks.pop("UNIT_PRICE")
    assert (failed["status"], failed["severity"], failed["reason"]) == (
        "FAILED",
        "HIGH",
        "CHECK_FAILED",
    )
    assert {row["status"] for row in checks.values()} == {"PASSED"}
    with tenant_context(tenant):
        alert = Alert.objects.get(code="risk_check_failed")
        assert alert.params == {"run": run["id"], "failed": 1, "total": 6}
    assert "ZeroDivisionError" in caplog.text and PRIVATE not in caplog.text


def test_every_proposal_and_line_is_checked_and_audited(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(risk, "BATCH", 2)
    with tenant_context(tenant):
        for sku in "ABC":
            make_item(sku)
        other = make_item("D")
        other.supplier_parts.update(supplier=Supplier.objects.create(name="Other"))
    run = generate(world).json()
    with tenant_context(tenant):
        for proposal in Proposal.objects.all():
            lines = list(
                ProposalLine.objects.filter(proposal=proposal).values_list("pk", flat=True)
            )
            stored = list(
                RiskCheck.objects.filter(proposal=proposal).values_list("line_id", "kind")
            )
            assert sorted(stored, key=str) == sorted(
                [(None, kind) for kind in ("NEW_SUPPLIER", "SPLIT_ORDER", "BUDGET_CAP")]
                + [(pk, kind) for pk in lines for kind in ("UNIT_PRICE", "QUANTITY", "DUPLICATE")],
                key=str,
            )
            events = AuditEvent.objects.filter(
                event_type="risk_check.created", target_id=str(proposal.pk)
            )
            assert {event.correlation_id for event in events} == {f"proposal-run-{run['id']}"}
            assert {event.actor_id for event in events} == {world.a.users["buyer"].pk}
            audited = [pk for event in events for pk in event.payload["ids"]]
            assert len(audited) == len(stored)


def test_no_proposal_without_its_checks(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error outside a single check undoes the whole generation."""

    def broken(*args: Any) -> Any:
        raise RuntimeError

    monkeypatch.setattr(risk, "_save", broken)
    with tenant_context(tenant):
        make_item("A")
    with pytest.raises(RuntimeError):
        generate(world)
    with tenant_context(tenant):
        assert not Proposal.objects.exists()


def test_the_database_keeps_an_outcome_as_it_was(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        make_item("A")
        generate(world)
        check = RiskCheck.objects.get(kind="UNIT_PRICE")
        with pytest.raises(DatabaseError, match="never change"), transaction.atomic():
            RiskCheck.objects.filter(pk=check.pk).update(severity="HIGH")
        values = {
            "proposal": check.proposal,
            "line": check.line,
            "kind": "UNIT_PRICE",
            "status": "FLAGGED",
            "severity": "HIGH",
            "reason": "PRICE_ABOVE_HISTORY",
            "rules_version": "risk-1",
        }
        for change, constraint in (
            ({}, "uniq_riskcheck_line_kind"),
            ({"line": None, "kind": "NEW_SUPPLIER"}, "uniq_riskcheck_proposal_kind"),
            ({"line": None}, "riskcheck_kind_fits_line"),
            ({"severity": None}, "riskcheck_severity_unless_passed"),
            (
                {"status": "PASSED", "reason": "PRICE_IN_RANGE"},
                "riskcheck_severity_unless_passed",
            ),
            ({"status": "PASSED", "severity": None}, "riskcheck_reason_fits_status"),
            ({"reason": "OTHER"}, "riskcheck_reason_fits_status"),
            (
                {"status": "FAILED", "severity": "MEDIUM", "reason": "CHECK_FAILED"},
                "riskcheck_failed_is_high",
            ),
        ):
            with pytest.raises(IntegrityError, match=f"{constraint}|UNIQUE"), transaction.atomic():
                RiskCheck.objects.create(**{**values, **change})


def test_every_reason_has_a_text() -> None:
    assert set(RISK_MESSAGES) == set(RiskReason)
