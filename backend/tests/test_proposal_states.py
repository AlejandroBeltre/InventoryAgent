"""S5-01 (FR-F1, NFR-3): the states of a proposal, who may change them, and what a new generation
and the stock on order make of them."""

from __future__ import annotations

import ast
import re
import threading
from datetime import timedelta
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from accounts.models import User
from audit.models import AuditEvent
from catalog.models import Item, Location, Supplier
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from forecasts.models import ForecastRun
from proposals import services, states
from proposals.approvals import approve
from proposals.contents import content_hash
from proposals.models import (
    Approval,
    Cancellation,
    DirectWriteForbidden,
    Placement,
    Proposal,
    Rejection,
    State,
)
from proposals.positions import StockPosition, read_positions
from proposals.risk import risk_severity, with_risk
from proposals.states import TRANSITIONS, IllegalTransition, change_state
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing
from tenants.models import Tenant

from engine.risk import RiskSeverity
from tests.dates import today
from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.test_proposals import (
    add_forecast,
    buy,
    count,
    forecast_run,
    generate,
    get,
    make_item,
    tenant,
)

__all__ = ["tenant"]  # the fixture

BACKEND = Path(__file__).resolve().parents[1]
DAY = timedelta(days=1)
PAIRS = list(product(State, State))
ALLOWED = {
    ("proposed", "approved"),
    ("proposed", "rejected"),
    ("proposed", "expired"),
    ("proposed", "cancelled"),
    ("approved", "ordered"),
    ("approved", "cancelled"),
    ("approved", "proposed"),
    ("ordered", "cancelled"),
}
DECISIONS = {
    "approve_proposal",
    "reject_proposal",
    "cancel_proposal",
    "mark_ordered",
    "decisions",
}
REASON: dict[str, Any] = {"reason": "no longer needed"}


def a_proposal(
    world: World, state: State = State.PROPOSED, *, overdue: bool | None = None
) -> Proposal:
    """A proposal of 24 of item A by supplier Main, brought to `state` through legal moves. Its time
    has passed when `overdue`, which only an expired one needs."""
    make_item("A")
    with pytest.MonkeyPatch.context() as patch:
        if state is State.EXPIRED if overdue is None else overdue:
            patch.setattr(services, "expires_at_of_new", lambda now: now - timedelta(minutes=1))
        assert generate(world).status_code == 201
    proposal: Proposal = Proposal.objects.get()
    return move(world, proposal, state)


def approve_now(proposal: Proposal, actor: Any) -> Approval:
    """With the text that its risk demands. Who may do it is not checked here."""
    severity = risk_severity(with_risk(Proposal.objects.all()).get(pk=proposal.pk))
    text = {"justification" if severity is RiskSeverity.HIGH else "reason": REASON["reason"]}
    seen = content_hash(proposal.pk)
    return approve(proposal.pk, actor=actor, seen_hash=seen, **text)


@pytest.mark.parametrize("state", list(State))
def test_the_list_splits_into_those_that_wait_and_the_others(
    world: World, tenant: Tenant, state: State
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world, state)
    waits = state is State.PROPOSED
    for asked in (True, False):
        rows = get(world, "proposal", waiting=str(asked).lower(), ordering="-state_changed_at")
        assert [row["id"] for row in rows] == ([proposal.pk] if asked is waits else [])


def record_cancellation(proposal: Proposal, actor: Any) -> Cancellation:
    """What the database asks for before an approved or ordered proposal is cancelled."""
    proposal.refresh_from_db()
    cancellation: Cancellation = Cancellation.objects.create(
        proposal=proposal,
        cancelled_from=proposal.state,
        content_hash=content_hash(proposal.pk),
        cancelled_by=actor,
        cancelled_at=timezone.now(),
        **REASON,
    )
    return cancellation


def record_placement(proposal: Proposal, actor: Any) -> Placement:
    """What the database asks for before an approved proposal is marked as ordered."""
    placement: Placement = Placement.objects.create(
        proposal=proposal,
        order_reference="PO-1",
        content_hash=content_hash(proposal.pk),
        placed_by=actor,
        placed_at=timezone.now(),
    )
    return placement


def order_now(proposal: Proposal, actor: Any) -> None:
    with transaction.atomic():
        record_placement(proposal, actor)
        change_state(proposal.pk, State.ORDERED, actor=actor)


def record_rejection(proposal: Proposal, actor: Any) -> Rejection:
    """What the database asks for before a transaction that rejects a proposal ends."""
    rejection: Rejection = Rejection.objects.create(
        proposal=proposal,
        content_hash=content_hash(proposal.pk),
        rejected_by=actor,
        rejected_at=timezone.now(),
        **REASON,
    )
    return rejection


def an_approver(tenant: Tenant) -> User:
    user = User.objects.create_user("second@example.com", PASSWORD)
    return member(user, tenant, "approver").user


def move(world: World, proposal: Proposal, state: State) -> Proposal:
    actor = world.a.users["approver"]
    if state in (State.APPROVED, State.ORDERED):
        approve_now(proposal, actor)
    if state is State.CANCELLED and Approval.objects.filter(proposal=proposal).exists():
        record_cancellation(proposal, actor)
    if state is State.ORDERED:
        record_placement(proposal, actor)
    if state is State.REJECTED:
        record_rejection(proposal, actor)
    if state not in (State.PROPOSED, State.APPROVED):
        change_state(proposal.pk, state, actor=actor, details=REASON)
    proposal.refresh_from_db()
    return proposal


def on_order(item: Item) -> tuple[Decimal, Any]:
    location = Location.objects.get(is_default=True)
    position: StockPosition = read_positions([item.pk], location_id=location.pk, as_of=today())[
        item.pk
    ]
    return position.on_order, position.oldest_open_order


# ---- every pair of states -----------------------------------------------------------------------


@pytest.mark.parametrize(("old", "new"), PAIRS)
def test_every_pair_of_states(world: World, tenant: Tenant, old: State, new: State) -> None:
    """Allowed moves change the state and are audited. The others raise and change nothing."""
    with tenant_context(tenant):
        to_expire = old is State.PROPOSED and new is State.EXPIRED
        proposal = a_proposal(world, old, overdue=to_expire or None)
        before = (proposal.state, proposal.approved_at)
        events = AuditEvent.objects.filter(
            target_model="proposals.Proposal", target_id=str(proposal.pk)
        )
        known = set(events.values_list("pk", flat=True))
        user = world.a.users["admin"]
        if (old, new) in ALLOWED:
            expected: dict[str, Any] = {**REASON, "from": old, "to": new}
            if new is State.APPROVED:
                approve_now(proposal, user)
                expected |= {"revision": 1, "risk_severity": "MEDIUM"}
            else:
                if new is State.CANCELLED and old is not State.PROPOSED:
                    record_cancellation(proposal, user)
                if new is State.ORDERED:
                    record_placement(proposal, user)
                if new is State.REJECTED:
                    record_rejection(proposal, user)
                change_state(proposal.pk, new, actor=user, details=REASON)
            if approval := Approval.objects.first():
                expected["approval"] = approval.pk
                if new in ("approved", "ordered"):
                    expected["content_hash"] = content_hash(proposal.pk)
                assert (approval.voided_at is None) == (new in ("approved", "ordered"))
            event = events.exclude(pk__in=known).get()
            assert event.payload == expected
            assert event.actor_id == user.pk
            name = "approval_voided" if new is State.PROPOSED else new
            assert event.event_type == f"proposal.{name}"
            proposal.refresh_from_db()
            assert proposal.state == new
            assert (proposal.approved_at is not None) == (new in ("approved", "ordered"))
            assert proposal.state_changed_at is not None
        else:
            with pytest.raises(IllegalTransition) as refused:
                change_state(proposal.pk, new, actor=user, details=REASON)
            assert (refused.value.current, refused.value.wanted) == (old, new)
            proposal.refresh_from_db()
            assert (proposal.state, proposal.approved_at) == before
            assert set(events.values_list("pk", flat=True)) == known


def test_the_table_has_every_state_and_only_the_agreed_moves() -> None:
    assert set(TRANSITIONS) == set(State)
    assert {(old, new) for old, after in TRANSITIONS.items() for new in after} == ALLOWED


def raw_state(proposal: Proposal, state: str) -> None:
    approved_at = timezone.now() if state in ("approved", "ordered") else None
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE proposals_proposal SET state = %s, approved_at = %s WHERE id = %s",
            [state, approved_at, proposal.pk],
        )


@pytest.mark.parametrize("old", State)
def test_the_database_has_the_same_table(world: World, tenant: Tenant, old: State) -> None:
    """Raw SQL, which passes by every check in Python."""
    with tenant_context(tenant):
        proposal = a_proposal(world, old)
        for new in State:
            if new == old:
                continue
            if (old, new) in ALLOWED:
                with transaction.atomic():
                    if new == "cancelled" and old != "proposed":
                        with pytest.raises(IntegrityError, match="only with a record"):
                            raw_state(proposal, new)
                        record_cancellation(proposal, world.a.users["admin"])
                    if new == "ordered":
                        with pytest.raises(IntegrityError, match="only with a record"):
                            raw_state(proposal, new)
                        record_placement(proposal, world.a.users["admin"])
                    raw_state(proposal, new)
                    transaction.set_rollback(True)
            else:
                with pytest.raises(IntegrityError, match="a proposal cannot go from"):
                    raw_state(proposal, new)
        proposal.refresh_from_db()
        assert proposal.state == old


def test_a_proposal_starts_as_proposed_and_has_a_date_only_with_an_approval(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
        for state in set(State) - {State.PROPOSED}:
            approved_at = timezone.now() if state in ("approved", "ordered") else None
            with pytest.raises(IntegrityError, match="starts as proposed"), transaction.atomic():
                Proposal.objects.bulk_create(  # passes by save()
                    [
                        Proposal(
                            run=proposal.run,
                            supplier=Supplier.objects.create(name=f"new {state}"),
                            supplier_name=f"new {state}",
                            created_by=proposal.created_by,
                            expires_at=proposal.expires_at,
                            state=state,
                            approved_at=approved_at,
                        )
                    ]
                )
        with transaction.atomic(), connection.cursor() as cursor:
            with pytest.raises(IntegrityError, match="approved_at_with_approval"):
                cursor.execute("UPDATE proposals_proposal SET state = 'approved'")
            transaction.set_rollback(True)


# ---- the only way to change a state -------------------------------------------------------------


def test_the_model_refuses_every_other_write_of_the_state(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
        now = timezone.now()
        proposal.state = State.APPROVED
        for write in (
            lambda: Proposal.objects.update(state="approved"),
            lambda: Proposal.objects.filter(pk=proposal.pk).update(approved_at=now),
            lambda: Proposal.objects.all_tenants().update(state="approved"),
            lambda: Proposal.objects.bulk_update([proposal], ["state"]),
            lambda: proposal.run.proposals.update(state="approved"),
            lambda: Proposal.objects.filter(pk=proposal.pk).delete(),
            lambda: proposal.delete(),
            lambda: proposal.save(),
            lambda: proposal.save(update_fields=["state"]),
            # A new instance with the id of a stored one, which Django would save with an UPDATE.
            lambda: Proposal(
                pk=proposal.pk,
                run=proposal.run,
                supplier=proposal.supplier,
                created_by=proposal.created_by,
                state="approved",
                approved_at=now,
            ).save(),
        ):
            with pytest.raises(DirectWriteForbidden):
                write()
        approve_now(proposal, world.a.users["approver"])
        copy = Proposal(
            pk=proposal.pk,
            run=proposal.run,
            supplier=proposal.supplier,
            supplier_name=proposal.supplier_name,
            created_by=proposal.created_by,
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            copy.save()
        proposal.refresh_from_db()
        assert proposal.state == "approved"


def test_only_an_expiry_has_no_person_and_a_cancelled_approval_has_a_reason(
    world: World, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
        for state in set(State) - {State.EXPIRED}:
            with pytest.raises(ValueError, match="a person must"):
                change_state(proposal.pk, state, actor=None)
        approve_now(proposal, world.a.users["approver"])
        for state in (State.APPROVED, State.ORDERED):
            if state is State.ORDERED:
                order_now(proposal, world.a.users["buyer"])
            for details in (None, {}, {"reason": None}, {"reason": "  "}):
                with pytest.raises(ValueError, match="needs a reason"):
                    change_state(
                        proposal.pk, State.CANCELLED, actor=world.a.users["buyer"], details=details
                    )
            proposal.refresh_from_db()
            assert proposal.state == state


def test_the_system_can_expire_a_proposal(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        proposal = change_state(a_proposal(world, overdue=True).pk, State.EXPIRED, actor=None)
        assert proposal.state == "expired"
        assert AuditEvent.objects.get(event_type="proposal.expired").actor_id is None


def test_a_change_that_cannot_be_audited_does_not_happen(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**_event: Any) -> None:
        raise RuntimeError("no audit")

    with tenant_context(tenant):
        proposal = a_proposal(world)
        monkeypatch.setattr("proposals.states.record_event", broken)
        with pytest.raises(RuntimeError, match="no audit"):
            change_state(proposal.pk, State.REJECTED, actor=world.a.users["approver"])
        proposal.refresh_from_db()
        assert proposal.state == "proposed"


def test_another_tenant_cannot_change_a_state(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
    with tenant_context(world.b.tenant), pytest.raises(Proposal.DoesNotExist):
        change_state(proposal.pk, State.REJECTED, actor=world.b.users["approver"])
    with pytest.raises(TenantContextMissing):
        change_state(proposal.pk, State.REJECTED, actor=world.a.users["approver"])


def test_every_caller_that_changes_a_state_is_listed() -> None:
    """CLAUDE.md rule 1: only the approve endpoint may approve, and only the cancel endpoint may
    cancel what was approved. Each caller is reviewed here."""
    writers: set[tuple[str, str]] = set()
    deciding: set[str] = set()
    raw: set[str] = set()
    named: set[str] = set()  # also finds an alias or a partial
    approving: set[str] = set()  # the modules that import approvals.py, in whatever way
    editing: set[str] = set()
    editors: set[str] = set()  # those that call edit_proposal
    for path in BACKEND.rglob("*.py"):
        name = path.relative_to(BACKEND).as_posix()
        if name.startswith("tests/") or "/migrations/" in name:
            continue
        text = path.read_text(encoding="utf-8")
        # Django's own write, which the model cannot refuse.
        assert not re.search(r"\._update\(", text), name
        if "checked_write" in text:
            raw.add(name)
        if "change_state" in text:
            named.add(name)
        if re.search(r"\bedit_proposal\(", text):
            editors.add(name)
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import | ast.ImportFrom):
                parts = {part for alias in node.names for part in alias.name.split(".")}
                if isinstance(node, ast.ImportFrom):
                    parts |= set((node.module or "").split("."))
                if "approvals" in parts:
                    approving.add(name)
                if "edits" in parts:
                    editing.add(name)
                if parts & DECISIONS:
                    deciding.add(name)
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if called == "change_state":
                wanted = node.args[1] if len(node.args) > 1 else None
                writers.add((name, ast.unparse(wanted) if wanted else "?"))
    assert writers == {
        ("proposals/services.py", "State.CANCELLED"),
        ("proposals/expiry.py", "State.EXPIRED"),
        ("proposals/approvals.py", "State.APPROVED"),
        ("proposals/decisions.py", "State.REJECTED"),
        ("proposals/decisions.py", "State.CANCELLED"),
        ("proposals/decisions.py", "State.ORDERED"),
        ("proposals/edits.py", "State.PROPOSED"),
    }
    # risk.py raises the revision when an approval finds another outcome.
    files = ("models", "states", "edits", "risk")
    assert raw == {f"proposals/{name}.py" for name in files}
    # The other three only mention it in a comment.
    comments = {"accounts/locking.py", "proposals/models.py", "proposals/contents.py"}
    assert named == comments | {name for name, _state in writers} | {"proposals/states.py"}
    # documents.py asks whether an order may be printed (S5-08).
    # Only decisions.py approves, and views.py has the endpoints that call it (S5-03). The
    # serializers ask it who may decide. Only it edits as well: views.py knows the errors (S5-16).
    assert approving == {"proposals/decisions.py", "proposals/views.py"}
    # connectors/requisitions.py asks the same as documents.py, and only reads (S6-06).
    assert deciding == {
        "connectors/requisitions.py",
        "proposals/documents.py",
        "proposals/serializers.py",
        "proposals/views.py",
    }
    documents = (BACKEND / "proposals/documents.py").read_text(encoding="utf-8")
    assert "from .decisions import Refused, one_decision, pdf_refusal\n" in documents
    requisitions = (BACKEND / "connectors/requisitions.py").read_text(encoding="utf-8")
    assert "from proposals.decisions import pdf_refusal\n" in requisitions
    assert editing == {f"proposals/{name}.py" for name in ("decisions", "views")}
    assert editors == {"proposals/edits.py", "proposals/decisions.py"}
    views = (BACKEND / "proposals/views.py").read_text(encoding="utf-8")
    assert "from .approvals import ProposalChanged, WrongText\n" in views
    assert "approvals." not in views
    serializers = (BACKEND / "proposals/serializers.py").read_text(encoding="utf-8")
    (imported,) = re.findall(r"from \.decisions import \(([^)]*)\)", serializers)
    assert set(imported.replace(",", " ").split()) == {
        "CANCEL_REFUSALS",
        "ORDER_REFUSALS",
        "PDF_REFUSALS",
        "REFUSALS",
        "Refusal",
        "approval_refusal",
        "cancel_refusal",
        "EDIT_REFUSALS",
        "edit_refusal",
        "mark_ordered_refusal",
        "pdf_refusal",
        "refusal",
    }


# ---- a new generation replaces the earlier proposals (owner decision 2026-12-28) ----------------


def test_a_new_generation_cancels_what_nobody_approved(world: World, tenant: Tenant) -> None:
    buyer, admin = world.a.users["buyer"], world.a.users["admin"]
    with tenant_context(tenant):
        first = a_proposal(world)
        forecast_run(buyer)
        run = generate(world, "admin").json()
        # The new run has no forecast of the item, so it proposes nothing. The old one still ends.
        first.refresh_from_db()
        assert (first.state, Proposal.objects.count()) == ("cancelled", 1)
        assert first.replaced_by_id == run["id"]
        assert first.lines.count() == 1  # stays in the record
        event = AuditEvent.objects.get(event_type="proposal.cancelled")
        assert (event.target_id, event.actor_id) == (str(first.pk), admin.pk)
        assert event.correlation_id == f"proposal-run-{run['id']}"
        assert event.payload == {
            "from": "proposed",
            "to": "cancelled",
            "replaced_by_run": run["id"],
        }
        done = AuditEvent.objects.filter(event_type="proposal_run.completed").latest("id")
        assert done.payload["cancelled"] == 1


@pytest.mark.parametrize("state", [s for s in State if s is not State.PROPOSED])
def test_a_new_generation_leaves_every_other_state(
    world: World, tenant: Tenant, state: State
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world, state)
        before = (proposal.state, proposal.approved_at)
        forecast_run(world.a.users["buyer"])
        assert generate(world).status_code == 201
        proposal.refresh_from_db()
        assert (proposal.state, proposal.approved_at) == before


def test_a_generation_that_is_refused_cancels_nothing(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError("stop")

    with tenant_context(tenant):
        proposal = a_proposal(world)
        assert generate(world).status_code == 409  # this forecast run has its proposals
        forecast_run(world.a.users["buyer"])
        monkeypatch.setattr(services, "_save_proposals", broken)
        with pytest.raises(RuntimeError, match="stop"):
            services.generate(world.a.users["buyer"])
        proposal.refresh_from_db()
        assert proposal.state == "proposed"
        assert not AuditEvent.objects.filter(event_type="proposal.cancelled").exists()


def test_a_new_generation_leaves_another_tenants_proposals(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
    with tenant_context(world.b.tenant):
        forecast_run(world.b.users["buyer"])
        services.generate(world.b.users["buyer"])
    with tenant_context(tenant):
        proposal.refresh_from_db()
        assert proposal.state == "proposed"


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks (PostgreSQL)")
@pytest.mark.parametrize(
    ("before", "during", "after", "on_order_then"),
    [
        (State.PROPOSED, State.APPROVED, State.APPROVED, "24.000"),
        (State.APPROVED, State.PROPOSED, State.CANCELLED, "0.000"),
    ],
)
def test_a_state_that_changes_during_a_generation_is_seen_by_it(
    transactional_audit_db: None,
    monkeypatch: pytest.MonkeyPatch,
    before: State,
    during: State,
    after: State,
    on_order_then: str,
) -> None:
    """The change holds its row first. The generation waits, and then plans with the new state."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer = member(User.objects.create_user("race@example.com", PASSWORD), tenant, "buyer").user
    approver = an_approver(tenant)
    with tenant_context(tenant):
        forecast_run(buyer)
        item = make_item("A")
        services.generate(buyer)
        first = Proposal.objects.get()
        if before is State.APPROVED:
            approve_now(first, approver)
        forecast_run(buyer)
    waiting = threading.Event()
    real = states.lock_proposed

    def lock() -> list[int]:
        waiting.set()
        return real()

    monkeypatch.setattr(services, "lock_proposed", lock)
    errors: list[BaseException] = []

    def request() -> None:
        try:
            with tenant_context(tenant):
                services.generate(buyer)
        except BaseException as exc:  # noqa: BLE001 (shown by the assertion below)
            errors.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=request)
    with tenant_context(tenant):
        with transaction.atomic():
            if during is State.APPROVED:
                approve_now(first, approver)
            else:
                change_state(first.pk, during, actor=buyer)
            thread.start()
            assert waiting.wait(20)
            thread.join(0.5)
            assert thread.is_alive()  # it waits for the change
        thread.join(30)
        assert errors == [] and not thread.is_alive()
        first.refresh_from_db()
        assert first.state == after
        plan = plan_of_run(item, ForecastRun.objects.latest("id"))
        assert plan.inputs["on_order"] == on_order_then


def plan_of_run(item: Item, run: ForecastRun) -> Any:
    return item.plans.get(run__forecast_run=run)


# ---- approved orders count as on order ----------------------------------------------------------


@pytest.mark.parametrize("state", State)
def test_only_an_approved_or_ordered_proposal_is_on_order(
    world: World, tenant: Tenant, state: State
) -> None:
    with tenant_context(tenant):
        a_proposal(world, state)
        counts = state in ("approved", "ordered")
        expected = (Decimal("24.000"), today()) if counts else (Decimal(0), None)
        assert on_order(Item.objects.get(sku="A")) == expected


def test_a_purchase_takes_the_place_of_the_approved_line(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        a_proposal(world, State.ORDERED)
        item = Item.objects.get(sku="A")
        other = make_item("OTHER")
        buy(other, 5, today())  # another item
        buy(item, 7, today() - 9 * DAY)  # ordered before the approval, and still open
        assert on_order(item) == (Decimal("31.000"), today() - 9 * DAY)
        # The supplier sends less, and it was the evening before in the local time zone.
        buy(item, 20, today() - DAY)
        assert on_order(item) == (Decimal("27.000"), today() - 9 * DAY)
        # Received: it is in the stock on hand, and the line stays settled.
        item.purchases.filter(quantity=20).update(received_date=today())
        assert on_order(item) == (Decimal("7.000"), today() - 9 * DAY)


def test_the_purchases_are_read_once(world: World, tenant: Tenant) -> None:
    """One recorded between two reads could settle the line without being on order itself."""
    with tenant_context(tenant):
        a_proposal(world, State.APPROVED)
        with CaptureQueriesContext(connection) as queries:
            assert on_order(Item.objects.get(sku="A"))[0] == 24
    read = [q["sql"] for q in queries if "history_purchase" in q["sql"]]
    assert sum("ordered_date" in sql for sql in read) == 1


def test_the_open_orders_are_read_before_the_stock(world: World, tenant: Tenant) -> None:
    """A purchase that is received between the two reads must not be missing from both."""
    with tenant_context(tenant):
        a_proposal(world, State.APPROVED)
        with CaptureQueriesContext(connection) as queries:
            on_order(Item.objects.get(sku="A"))
    tables = ("proposals_proposalline", "history_purchase", "history_stockrecord")
    first = [next(i for i, q in enumerate(queries) if f'FROM "{t}"' in q["sql"]) for t in tables]
    assert first == sorted(first)


def test_a_purchase_from_another_supplier_settles_nothing(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        a_proposal(world, State.APPROVED)
        item = Item.objects.get(sku="A")
        buy(item, 3, today())
        item.purchases.update(supplier=Supplier.objects.create(name="Other"))
        assert on_order(item) == (Decimal("27.000"), today())


def test_one_purchase_settles_one_approved_order(world: World, tenant: Tenant) -> None:
    buyer = world.a.users["buyer"]
    with tenant_context(tenant):
        a_proposal(world, State.APPROVED)
        item = Item.objects.get(sku="A")
        first = Proposal.objects.get()
        forecast_run(buyer)
        add_forecast(item, weeks=9)
        count(item, 0, today())
        item.supplier_parts.update(lead_time_days=40)
        services.generate(buyer)
        second = Proposal.objects.exclude(pk=first.pk).get()
        quantity = second.lines.get().quantity
        move(world, second, State.APPROVED)
        assert on_order(item)[0] == 24 + quantity
        buy(item, 24, today())
        assert on_order(item)[0] == 24 + quantity  # the purchase, and the second order
        buy(item, quantity, today())
        assert on_order(item)[0] == 24 + quantity


def test_an_approved_order_is_not_proposed_again(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        a_proposal(world, State.APPROVED)
        item = Item.objects.get(sku="A")
        forecast_run(world.a.users["buyer"])
        add_forecast(item)
        assert generate(world).json()["no_order_items"] == 1
        plan = plan_of_run(item, ForecastRun.objects.latest("id"))
        assert (plan.reason, plan.inputs["on_order"]) == ("ENOUGH_STOCK", "24.000")
