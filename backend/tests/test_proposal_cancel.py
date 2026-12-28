"""S5-14 (FR-F1, NFR-3): a buyer or an admin cancels an approved or ordered purchase order."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from decimal import Decimal
from importlib import import_module
from typing import Any

import pytest
from accounts.models import MfaCredential, User
from accounts.permissions import lock_allowed_actions
from audit.models import AuditEvent
from catalog.models import Item, Supplier
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.urls import reverse
from django.utils import timezone
from forecasts.models import ForecastRun
from proposals import decisions, services
from proposals.contents import content_hash
from proposals.decisions import CancelRefusal, Refused, cancel_proposal
from proposals.edits import LineEdit, edit_proposal
from proposals.models import (
    Approval,
    Cancellation,
    DirectWriteForbidden,
    Proposal,
    State,
)
from proposals.serializers import RECENT_CANCELLATION_DAYS, ProposalDetailSerializer
from proposals.states import change_state
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa
from tests.test_proposal_decisions import POSTGRES, answer, change_member, detail, post
from tests.test_proposal_expiry import at
from tests.test_proposal_states import a_proposal, approve_now, on_order, plan_of_run
from tests.test_proposals import add_forecast, forecast_run, generate, make_item, part, tenant

__all__ = ["tenant"]  # the fixture

SECOND = timedelta(seconds=1)
BOTH = pytest.mark.parametrize("state", [State.APPROVED, State.ORDERED])


@pytest.fixture
def order(world: World, tenant: Tenant) -> Proposal:
    """24 of A from Main, made by the buyer and approved by the approver."""
    for role in ("buyer", "admin"):
        enable_mfa(world.a.users[role])
    with tenant_context(tenant):
        return a_proposal(world, State.APPROVED)


def mark_ordered(world: World, order: Proposal) -> None:
    with tenant_context(order.tenant):
        change_state(order.pk, State.ORDERED, actor=world.a.users["buyer"])


def body_for(shown: dict[str, Any]) -> dict[str, Any]:
    return {
        "reason": "The supplier cannot deliver",
        "content_hash": shown["content_hash"],
        "state": shown["state"],
    }


def cancel(order: Proposal, user: User, **changes: Any) -> Any:
    """The request of somebody who just read the order, with these changes."""
    return post("cancel", order.pk, user, {**body_for(detail(order, user)), **changes})


def not_cancelled(order: Proposal, state: State = State.APPROVED) -> bool:
    with tenant_context(order.tenant):
        order.refresh_from_db()
        return (
            order.state == state
            and not Cancellation.objects.exists()
            and not AuditEvent.objects.filter(event_type="proposal.cancelled").exists()
            and Approval.objects.filter(voided_at__isnull=True).count() == 1
        )


# ---- cancelling ---------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_a_buyer_or_an_admin_cancels_with_a_reason(
    world: World, tenant: Tenant, order: Proposal, role: str, state: State
) -> None:
    """The buyer here created the order: that stops an approval, and not this."""
    user = world.a.users[role]
    if state is State.ORDERED:
        mark_ordered(world, order)
    shown = detail(order, user)
    assert (shown["cancel_refusal"], shown["cancellation"]) == (None, None)
    response = cancel(order, user, reason="  Never\ndelivered ")
    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["state"], body["replaced_by_run"]) == ("cancelled", None)
    assert body["cancel_refusal"] == "proposal_not_approved"
    assert body["cancellation"] == {
        "cancelled_by": {"id": user.pk, "email": user.email},
        "cancelled_at": body["cancellation"]["cancelled_at"],
        "cancelled_from": state,
        "reason": "Never\ndelivered",
        "content_hash": shown["content_hash"],
    }
    # The approval stays in the record, and does not count any more.
    assert body["approval"]["reason"] == shown["approval"]["reason"]
    assert body["approval"]["voided_by"]["id"] == user.pk
    with tenant_context(tenant):
        event = AuditEvent.objects.get(event_type="proposal.cancelled")
        assert event.actor_id == user.pk
        assert event.payload == {
            "from": state,
            "to": "cancelled",
            "reason": "Never\ndelivered",
            "cancellation": Cancellation.objects.get().pk,
            "content_hash": shown["content_hash"],
            "approval": Approval.objects.get().pk,
        }


@BOTH
def test_a_cancelled_order_is_not_on_order_and_its_item_is_proposed_again(
    world: World, tenant: Tenant, order: Proposal, state: State
) -> None:
    buyer = world.a.users["buyer"]
    if state is State.ORDERED:
        mark_ordered(world, order)
    with tenant_context(tenant):
        item = Item.objects.get(sku="A")
        assert on_order(item)[0] == 24
    assert cancel(order, buyer).status_code == 200
    with tenant_context(tenant):
        assert on_order(item) == (Decimal(0), None)
        forecast_run(buyer)
        add_forecast(item)
        assert generate(world).json()["order_items"] == 1
        plan = plan_of_run(item, ForecastRun.objects.latest("id"))
        assert plan.inputs["on_order"] == "0.000"
        again = Proposal.objects.exclude(pk=order.pk).get()
        assert (again.state, again.lines.get().quantity) == ("proposed", 24)
        order.refresh_from_db()
        assert (order.state, order.replaced_by_id) == ("cancelled", None)


def test_the_approver_sees_that_an_item_was_in_a_cancelled_order(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """It may have been placed, and arrive although it was cancelled here."""
    buyer, approver = world.a.users["buyer"], world.a.users["approver"]
    mark_ordered(world, order)
    with tenant_context(tenant):
        item = Item.objects.get(sku="A")
        other = make_item("B")  # in the new proposal, and in no cancelled order
    assert cancel(order, buyer, reason="Late").status_code == 200
    assert detail(order, approver)["recent_cancellations"] == []  # it waits for nothing
    with tenant_context(tenant):
        forecast_run(buyer)
        for each in (item, other):
            add_forecast(each)
        assert generate(world).status_code == 201
        again = Proposal.objects.exclude(pk=order.pk).get()
        assert again.lines.count() == 2
        cancelled_at = Cancellation.objects.get().cancelled_at
    (shown,) = detail(again, approver)["recent_cancellations"]
    assert datetime.fromisoformat(shown.pop("cancelled_at")) == cancelled_at
    assert shown == {
        "item": item.pk,
        "proposal": order.pk,
        "quantity": "24.000",
        "stock_unit": item.stock_unit,
        "cancelled_from": "ordered",
        "reason": "Late",
    }
    # It counts from when the new proposal was made, so it does not go away while that one waits.
    days = timedelta(days=RECENT_CANCELLATION_DAYS)
    for made, visible in ((cancelled_at + days, 1), (cancelled_at + days + SECOND, 0)):
        with tenant_context(tenant):
            again.created_at = made
            found = ProposalDetailSerializer().get_recent_cancellations(again)
            assert len(found) == visible
    with tenant_context(tenant):
        # An item that is taken out of the proposal is not shown any more.
        line = again.lines.get(item=item)
        edit_proposal(again.pk, actor=world.a.users["admin"], remove=[line.pk])
    assert detail(again, approver)["recent_cancellations"] == []


def test_every_cancelled_order_is_shown_and_only_with_the_items_it_had(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """The newest first, from any supplier, and to whoever only looks."""
    buyer, viewer = world.a.users["buyer"], world.a.users["viewer"]
    assert cancel(order, buyer, reason="first").status_code == 200

    def generated() -> Proposal:
        forecast_run(buyer)
        for each in (item, other):
            add_forecast(each)
        assert generate(world).status_code == 201
        found: Proposal = Proposal.objects.get(state=State.PROPOSED)
        assert found.lines.count() == 2
        return found

    with tenant_context(tenant):
        item, other = Item.objects.get(sku="A"), make_item("B")
        second = generated()
        supplier = Supplier.objects.create(name="Second")
        part(item, supplier="Second", unit_cost="99")
        # B is taken out before the order is approved, so nobody ordered it.
        removed = second.lines.get(item=other)
        edit_proposal(
            second.pk, actor=world.a.users["admin"], remove=[removed.pk], supplier_id=supplier.pk
        )
        approve_now(second, world.a.users["approver"])
    assert cancel(second, buyer, reason="second").status_code == 200
    with tenant_context(tenant):
        waiting = generated()

    shown = detail(waiting, viewer)["recent_cancellations"]
    assert [(each["item"], each["proposal"], each["reason"]) for each in shown] == [
        (item.pk, second.pk, "second"),
        (item.pk, order.pk, "first"),
    ]
    stranger = World.client_for(world.b.users["admin"])
    foreign, missing = (
        stranger.get(reverse("proposals:proposal-detail", args=[pk])) for pk in (waiting.pk, 10**9)
    )
    assert (foreign.status_code, foreign.content) == (404, missing.content)


def test_a_cancelled_order_is_final(world: World, tenant: Tenant, order: Proposal) -> None:
    buyer, approver = world.a.users["buyer"], world.a.users["approver"]
    enable_mfa(approver)
    old = body_for(detail(order, buyer))
    assert cancel(order, buyer).status_code == 200
    assert answer(post("cancel", order.pk, buyer, old)) == (409, "proposal_not_approved")
    shown = detail(order, approver)
    body = {"reason": "x", "content_hash": shown["content_hash"], "revision": shown["revision"]}
    assert answer(post("approve", order.pk, approver, body)) == (409, "proposal_not_waiting")
    with tenant_context(tenant):
        assert Cancellation.objects.count() == 1


def test_who_only_looks_does_not_see_the_email(world: World, order: Proposal) -> None:
    buyer = world.a.users["buyer"]
    assert cancel(order, buyer).status_code == 200
    body = detail(order, world.a.users["viewer"])
    assert body["cancellation"]["cancelled_by"] == {"id": buyer.pk, "email": None}
    assert buyer.email not in str(body)


def test_an_inactive_supplier_does_not_stop_a_cancellation(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        Supplier.objects.update(is_active=False)
    assert cancel(order, world.a.users["buyer"]).status_code == 200


def test_the_longest_reason_fits_in_the_audit_log(world: World, order: Proposal) -> None:
    response = cancel(order, world.a.users["buyer"], reason="\U0001f4e6" * 1000)
    assert response.status_code == 200, response.content


# ---- what is refused ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"reason": ""},
        {"reason": " \n "},
        {"reason": None},
        {"reason": "x" * 1001},
        {"reason": "a\x00b"},
        {"content_hash": ""},
        {"content_hash": None},
        {"state": None},
        {"state": "proposed"},
        {"state": "cancelled"},
    ],
)
def test_a_bad_body_is_refused(world: World, order: Proposal, changes: dict[str, Any]) -> None:
    response = cancel(order, world.a.users["buyer"], **changes)
    assert answer(response) == (400, "invalid_request")
    assert set(response.json()["errors"]) == set(changes)
    assert not_cancelled(order)


def test_every_field_is_required(world: World, order: Proposal) -> None:
    buyer = world.a.users["buyer"]
    whole = body_for(detail(order, buyer))
    for name in whole:
        response = post("cancel", order.pk, buyer, {k: v for k, v in whole.items() if k != name})
        assert answer(response) == (400, "invalid_request")
        assert set(response.json()["errors"]) == {name}
    assert not_cancelled(order)


@pytest.mark.parametrize(("role", "elevated"), [("approver", 0), ("approver", 1), ("viewer", 0)])
def test_nobody_else_cancels(world: World, order: Proposal, role: str, elevated: int) -> None:
    user = world.a.users[role]
    enable_mfa(user)
    if elevated:
        change_member(user, can_approve_risky=True)
    assert detail(order, user)["cancel_refusal"] == "role"
    assert answer(cancel(order, user)) == (403, "permission_denied")
    assert not_cancelled(order)


@pytest.mark.parametrize("state", [State.PROPOSED, State.REJECTED, State.EXPIRED, State.CANCELLED])
def test_only_an_approved_or_ordered_one_is_cancelled(
    world: World, tenant: Tenant, state: State
) -> None:
    """A proposal that waits for a decision is rejected, or replaced by the next generation."""
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    with tenant_context(tenant):
        order = a_proposal(world, state)
    assert detail(order, buyer)["cancel_refusal"] == "proposal_not_approved"
    for seen in ("approved", "ordered"):
        assert answer(cancel(order, buyer, state=seen)) == (409, "proposal_not_approved")
    with tenant_context(tenant):
        order.refresh_from_db()
        assert order.state == state
        assert not Cancellation.objects.exists()


def test_it_needs_a_fresh_mfa_proof(
    world: World, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    buyer = world.a.users["buyer"]
    body = body_for(detail(order, buyer))
    url = reverse("proposals:proposal-cancel", args=[order.pk])
    client = World.client_for(buyer)
    with monkeypatch.context() as patch:
        at(patch, timezone.now() + timedelta(minutes=6))
        assert answer(client.post(url, body, format="json")) == (403, "step_up_required")
    assert not_cancelled(order)
    assert client.post(url, body, format="json").status_code == 200


def test_a_buyer_without_mfa_cancels_nothing(world: World, tenant: Tenant, order: Proposal) -> None:
    other = member(User.objects.create_user("no-mfa@example.com", PASSWORD), tenant, "buyer").user
    assert answer(cancel(order, other)) == (403, "step_up_required")
    assert not_cancelled(order)


def test_an_order_that_was_placed_meanwhile_is_not_cancelled_unseen(
    world: World, order: Proposal
) -> None:
    buyer = world.a.users["buyer"]
    old = body_for(detail(order, buyer))
    mark_ordered(world, order)
    assert answer(post("cancel", order.pk, buyer, old)) == (409, "proposal_changed")
    assert not_cancelled(order, State.ORDERED)
    assert cancel(order, buyer).status_code == 200


def test_an_order_with_other_contents_is_not_cancelled_unseen(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """Edited and approved again since the page was opened."""
    buyer = world.a.users["buyer"]
    old = body_for(detail(order, buyer))
    with tenant_context(tenant):
        line = order.lines.get()
        edit_proposal(
            order.pk, actor=world.a.users["admin"], lines={line.pk: LineEdit(quantity=Decimal(36))}
        )
        approve_now(order, world.a.users["approver"])
    assert answer(post("cancel", order.pk, buyer, old)) == (409, "proposal_changed")
    assert not_cancelled(order)


def test_another_tenants_order_is_like_a_missing_one(world: World, order: Proposal) -> None:
    stranger = world.b.users["admin"]
    enable_mfa(stranger)
    body = body_for(detail(order, world.a.users["buyer"]))
    foreign, missing = (post("cancel", pk, stranger, body) for pk in (order.pk, 10**9))
    assert answer(foreign) == (404, "not_found")
    assert foreign.content == missing.content
    assert not_cancelled(order)


def test_the_role_and_the_proof_are_read_again_inside(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """The request may have waited for a lock since its permission checks."""
    buyer = world.a.users["buyer"]

    def stale() -> None:
        assert connection.in_atomic_block
        raise RuntimeError("stale")

    with tenant_context(tenant):
        seen: dict[str, Any] = {
            "reason": "x",
            "seen_hash": content_hash(order.pk),
            "seen_state": "approved",
        }
        with pytest.raises(RuntimeError, match="stale"):
            cancel_proposal(order.pk, actor=buyer, check_mfa=stale, **seen)
        for change in ({"role": "viewer"}, {"role": "buyer", "is_active": False}):
            change_member(buyer, **change)
            with pytest.raises(Refused) as refused:
                cancel_proposal(order.pk, actor=buyer, check_mfa=lambda: None, **seen)
            assert refused.value.reason is CancelRefusal.ROLE
        for reason in (" ", "x" * 1001):
            with pytest.raises(ValueError, match="needs a reason"):
                cancel_proposal(
                    order.pk, actor=buyer, check_mfa=lambda: None, **{**seen, "reason": reason}
                )
    assert not_cancelled(order)


def test_a_proof_or_a_role_that_ends_during_the_wait_does_not_count(
    world: World, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The endpoint passes the real check into the transaction, and answers with its own text."""
    buyer = world.a.users["buyer"]

    def demoted(user: User) -> Any:
        change_member(user, role="viewer")
        return lock_allowed_actions(user)

    def reset(user: User) -> Any:
        MfaCredential.objects.filter(user=user).delete()
        return lock_allowed_actions(user)

    with monkeypatch.context() as patch:
        patch.setattr(decisions, "lock_allowed_actions", demoted)
        response = cancel(order, buyer)
    assert answer(response) == (403, "role")
    assert "Only a buyer or an administrator" in response.json()["detail"]
    change_member(buyer, role="buyer")
    monkeypatch.setattr(decisions, "lock_allowed_actions", reset)
    assert answer(cancel(order, buyer)) == (403, "step_up_required")
    assert not_cancelled(order)


def test_the_refusals_are_in_both_languages(world: World, tenant: Tenant, order: Proposal) -> None:
    buyer = world.a.users["buyer"]
    old = body_for(detail(order, buyer))
    assert cancel(order, buyer).status_code == 200
    texts = [
        post("cancel", order.pk, buyer, old, language).json()["detail"] for language in ("en", "es")
    ]
    assert texts == [
        "Only an approved or ordered purchase order can be cancelled.",
        "Solo se puede cancelar una orden de compra aprobada o pedida.",
    ]


# ---- the record ---------------------------------------------------------------------------------


def test_a_cancellation_never_changes(world: World, tenant: Tenant, order: Proposal) -> None:
    assert cancel(order, world.a.users["buyer"]).status_code == 200
    with tenant_context(tenant):
        cancellation = Cancellation.objects.get()
        cancellation.reason = "other"
        for write in (
            cancellation.save,
            cancellation.delete,
            Cancellation.objects.all().delete,
            lambda: Cancellation.objects.update(reason="other"),
        ):
            with pytest.raises(DirectWriteForbidden):
                write()
        with pytest.raises(IntegrityError, match="never change"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("UPDATE proposals_cancellation SET reason = 'other'")
    apps = MigrationLoader(connection).project_state(("proposals", "0009_cancellation")).apps
    migration = import_module("proposals.migrations.0009_cancellation")
    with pytest.raises(RuntimeError, match="Refusing to reverse"):
        migration.refuse_to_lose_records(apps, None)


def test_the_database_asks_for_the_record_of_that_state(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """One made while it was approved does not cover an order that was placed since."""
    buyer = world.a.users["buyer"]
    with tenant_context(tenant):
        common: dict[str, Any] = {
            "proposal": order,
            "content_hash": "1:x",
            "cancelled_by": buyer,
            "cancelled_at": timezone.now(),
        }
        for bad in ({"cancelled_from": "proposed"}, {"reason": ""}, {"content_hash": ""}):
            values = {"cancelled_from": "approved", "reason": "x", **common, **bad}
            with pytest.raises(IntegrityError, match="cancellation_"), transaction.atomic():
                Cancellation.objects.create(**values)
        with pytest.raises(IntegrityError, match="only with a record"), transaction.atomic():
            change_state(order.pk, State.CANCELLED, actor=buyer, details={"reason": "x"})
        with transaction.atomic():
            Cancellation.objects.create(cancelled_from="approved", reason="x", **common)
            change_state(order.pk, State.ORDERED, actor=buyer)
            with pytest.raises(IntegrityError, match="only with a record"), transaction.atomic():
                change_state(order.pk, State.CANCELLED, actor=buyer, details={"reason": "x"})
            order.refresh_from_db()
            assert order.state == "ordered"
            transaction.set_rollback(True)  # a commit would refuse the record that is left


# ---- at the same time ---------------------------------------------------------------------------


@POSTGRES
def test_a_cancellation_waits_for_a_generation_and_only_one_wins(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A generation holds the tenant row. The order that it counted is not cancelled under it."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer, admin, approver = [
        member(User.objects.create_user(f"{role}@example.com", PASSWORD), tenant, role).user
        for role in ("buyer", "admin", "approver")
    ]
    with tenant_context(tenant):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        order = Proposal.objects.get()
        approve_now(order, approver)
        change_state(order.pk, State.ORDERED, actor=buyer)
        seen = content_hash(order.pk)
    results: list[object] = []

    def run(actor: User) -> None:
        try:
            with tenant_context(tenant):
                cancel_proposal(
                    order.pk,
                    actor=actor,
                    check_mfa=lambda: None,
                    reason="x",
                    seen_hash=seen,
                    seen_state="ordered",
                )
            results.append("cancelled")
        except Exception as exc:  # noqa: BLE001 (checked below)
            results.append(exc)
        finally:
            connection.close()

    with monkeypatch.context() as patch, tenant_context(tenant), transaction.atomic():
        patch.setattr(decisions, "LOCK_TIMEOUT", 200)
        Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
        thread = threading.Thread(target=run, args=(buyer,))
        thread.start()
        thread.join(20)
    assert [type(result) for result in results] == [decisions.Busy]
    results.clear()

    threads = [threading.Thread(target=run, args=(actor,)) for actor in (buyer, admin)]
    with tenant_context(tenant), transaction.atomic():
        Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(0.5)
            assert thread.is_alive()
    for thread in threads:
        thread.join(20)
    (lost,) = [result for result in results if result != "cancelled"]
    assert len(results) == 2
    assert isinstance(lost, Refused) and lost.reason is CancelRefusal.NOT_APPROVED
    with tenant_context(tenant):
        order.refresh_from_db()
        assert (order.state, Cancellation.objects.count()) == ("cancelled", 1)
