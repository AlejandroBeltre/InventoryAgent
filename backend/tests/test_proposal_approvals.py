"""S5-02 (FR-F3, NFR-3): an approval is bound to the exact contents of a proposal."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from decimal import Decimal
from importlib import import_module
from typing import Any

import pytest
from accounts.models import User
from audit.models import AuditEvent
from catalog.models import Item, Supplier, SupplierPart
from catalog.services import InactiveReference
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.urls import reverse
from django.utils import timezone
from proposals import services
from proposals.approvals import ProposalChanged, WrongText, approve
from proposals.contents import canonical_contents, content_hash
from proposals.edits import InvalidEdit, LineEdit, NotEditable, edit_proposal
from proposals.models import (
    Approval,
    DirectWriteForbidden,
    Proposal,
    ProposalEdit,
    ProposalLine,
    RiskCheck,
    State,
)
from proposals.states import ApprovalMismatch, IllegalTransition, change_state
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.test_proposal_states import an_approver, approve_now, move, on_order, record_placement
from tests.test_proposals import forecast_run, generate, get, make_item, part, tenant

__all__ = ["tenant"]  # the fixture

POSTGRES = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs PostgreSQL locks or deferred triggers"
)
FROZEN = "change only while it is proposed"
MORE = LineEdit(quantity=Decimal(36))


@pytest.fixture
def order(world: World, tenant: Tenant) -> Proposal:
    """24 of A and 24 of B from Main at 2.50. Other sells both too, dearer."""
    with tenant_context(tenant):
        for sku in ("A", "B"):
            part(make_item(sku), "Other", unit_cost="3.0000", pack_size=6)
        assert generate(world).status_code == 201
        proposal: Proposal = Proposal.objects.get()
        return proposal


def bring_to(world: World, order: Proposal, state: State) -> None:
    with pytest.MonkeyPatch.context() as patch:
        if state is State.EXPIRED:  # only after its time has passed
            patch.setattr(timezone, "now", lambda: order.expires_at)
        move(world, order, state)


def line_of(proposal: Proposal, sku: str) -> ProposalLine:
    line: ProposalLine = proposal.lines.get(item__sku=sku)
    return line


def detail(world: World, proposal: Proposal, role: str = "viewer") -> dict[str, Any]:
    url = reverse("proposals:proposal-detail", args=[proposal.pk])
    response = World.client_for(world.a.users[role]).get(url)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


# ---- the canonical form and its hash ------------------------------------------------------------


def test_the_canonical_form_is_exact(tenant: Tenant, order: Proposal) -> None:
    """Pinned: another form needs another FORMAT."""
    with tenant_context(tenant):
        a, b = line_of(order, "A"), line_of(order, "B")
        lines = ",".join(
            f'{{"id":{line.pk},"item":{line.item_id},"name":"name {sku}","pack_size":"12.000",'
            f'"pack_unit":"box","quantity":"24.000","sku":"{sku}","stock_unit":"bag",'
            f'"supplier_part":{line.supplier_part_id},"unit_cost":"2.5000"}}'
            for sku, line in (("A", a), ("B", b))
        )
        expected = (
            f'{{"currency":null,"format":"1","lines":[{lines}],"proposal":{order.pk},'
            f'"supplier":{order.supplier_id},"supplier_name":"Main","tenant":{tenant.pk}}}'
        )
        assert canonical_contents(order.pk) == expected
        digest = hashlib.sha256(expected.encode()).hexdigest()
        assert content_hash(order.pk) == f"1:{digest}"


def test_only_the_contents_change_the_hash(world: World, tenant: Tenant, order: Proposal) -> None:
    with tenant_context(tenant):
        before = content_hash(order.pk)
        approve_now(order, world.a.users["approver"])
        assert content_hash(order.pk) == before
        record_placement(order, world.a.users["buyer"])
        change_state(order.pk, State.ORDERED, actor=world.a.users["buyer"])
        assert content_hash(order.pk) == before


def test_a_change_in_the_catalog_does_not_change_an_approved_order(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """What was approved is what the order shows, whatever its item and supplier are called now."""
    with tenant_context(tenant):
        approval = approve_now(order, world.a.users["approver"])
        Item.objects.filter(sku="A").update(sku="X", name="x", stock_unit="kg")
        SupplierPart.objects.update(pack_size=7, pack_unit="can", unit_cost=9)
        Supplier.objects.filter(name="Main").update(name="Else")
        assert content_hash(order.pk) == approval.content_hash
    body = detail(world, order)
    assert (body["state"], body["supplier_name"]) == ("approved", "Main")
    line = get(world, "proposalline", proposal=order.pk, search="name A")[0]
    assert (line["item_sku"], line["item_name"], line["stock_unit"]) == ("A", "name A", "bag")
    assert (line["pack_size"], line["pack_unit"], line["unit_cost"]) == ("12.000", "box", "2.5000")
    with tenant_context(tenant):
        record_placement(order, world.a.users["buyer"])
        change_state(order.pk, State.ORDERED, actor=world.a.users["buyer"])


def test_there_is_no_hash_of_another_tenants_proposal(world: World, order: Proposal) -> None:
    with tenant_context(world.b.tenant), pytest.raises(Proposal.DoesNotExist):
        content_hash(order.pk)


# ---- approving ----------------------------------------------------------------------------------


def test_an_approval_keeps_the_hash_the_person_and_the_reason(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        seen = content_hash(order.pk)
        approval = approve(order.pk, actor=approver, reason=" needed ", seen_hash=seen)
        order.refresh_from_db()
        assert (order.state, order.approved_at) == ("approved", approval.approved_at)
        stored = Approval.objects.get()
        assert (stored.content_hash, stored.approved_by_id, stored.reason, stored.voided_at) == (
            seen,
            approver.pk,
            "needed",
            None,
        )


def test_contents_that_changed_since_they_were_seen_are_not_approved(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        seen = content_hash(order.pk)
        edit_proposal(
            order.pk,
            actor=world.a.users["admin"],
            lines={line_of(order, "A").pk: MORE},
        )
        for wrong in (seen, "", "1:"):
            with pytest.raises(ProposalChanged):
                approve(order.pk, actor=approver, reason="x", seen_hash=wrong)
        order.refresh_from_db()
        assert order.state == "proposed"
        assert not Approval.objects.exists()


@pytest.mark.parametrize(
    ("reason", "error"), [("", WrongText), ("  ", WrongText), ("x" * 1001, ValueError)]
)
def test_an_approval_needs_a_reason(
    world: World, tenant: Tenant, order: Proposal, reason: str, error: type[Exception]
) -> None:
    with tenant_context(tenant), pytest.raises(error, match="reason"):
        approve(
            order.pk,
            actor=world.a.users["approver"],
            reason=reason,
            seen_hash=content_hash(order.pk),
        )


@pytest.mark.parametrize("state", [s for s in State if s is not State.PROPOSED])
def test_only_a_proposed_one_can_be_approved(
    world: World, tenant: Tenant, order: Proposal, state: State
) -> None:
    with tenant_context(tenant):
        bring_to(world, order, state)
        known = Approval.objects.count()
        with pytest.raises(IllegalTransition):
            approve_now(order, world.a.users["approver"])
        assert Approval.objects.count() == known


def test_the_state_cannot_become_approved_without_an_approval(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        with pytest.raises(ApprovalMismatch):
            change_state(order.pk, State.APPROVED, actor=approver)
        # Nor with one of other contents.
        with pytest.raises(ApprovalMismatch), transaction.atomic():
            Approval.objects.create(
                proposal=order,
                content_hash="1:other",
                approved_by=approver,
                approved_at=timezone.now(),
                reason="x",
            )
            change_state(order.pk, State.APPROVED, actor=approver)
        # Nor again with one that was voided.
        approve_now(order, approver)
        change_state(order.pk, State.PROPOSED, actor=approver)
        with pytest.raises(ApprovalMismatch):
            change_state(order.pk, State.APPROVED, actor=approver)
        approve_now(order, approver)
        assert [approval.voided_at is None for approval in Approval.objects.all()] == [False, True]


# ---- every edit voids the approval --------------------------------------------------------------


def edit_quantity(order: Proposal, actor: Any) -> None:
    line = line_of(order, "A")
    edit_proposal(order.pk, actor=actor, lines={line.pk: LineEdit(quantity=Decimal("24.001"))})
    assert line_of(order, "A").quantity == Decimal("24.001")


def edit_price(order: Proposal, actor: Any) -> None:
    line = line_of(order, "A")
    edit_proposal(order.pk, actor=actor, lines={line.pk: LineEdit(unit_cost=Decimal("2.5001"))})
    assert line_of(order, "A").unit_cost == Decimal("2.5001")


def edit_supplier(order: Proposal, actor: Any) -> None:
    other = Supplier.objects.get(name="Other")
    edit_proposal(order.pk, actor=actor, supplier_id=other.pk)
    saved = Proposal.objects.get()
    assert (saved.supplier_id, saved.supplier_name) == (other.pk, "Other")
    for line in order.lines.select_related("supplier_part"):
        assert (line.supplier_part.supplier_id, line.unit_cost) == (other.pk, Decimal(3))
        assert (line.pack_size, line.pack_unit) == (Decimal(6), "box")


def remove_line(order: Proposal, actor: Any) -> None:
    line = line_of(order, "A")
    edit_proposal(order.pk, actor=actor, remove=[line.pk])
    assert line_of(order, "A").removed_at is not None  # it stays as a record


EDITS = pytest.mark.parametrize("edit", [edit_quantity, edit_price, edit_supplier, remove_line])


@EDITS
def test_an_edit_after_the_approval_voids_it(
    world: World, tenant: Tenant, order: Proposal, edit: Callable[[Proposal, Any], None]
) -> None:
    buyer, approver = world.a.users["buyer"], world.a.users["approver"]
    with tenant_context(tenant):
        approve_now(order, approver)
        edit(order, buyer)
        order.refresh_from_db()
        assert (order.state, order.approved_at, order.revision) == ("proposed", None, 2)
        void = Approval.objects.get()
        assert void.voided_at is not None and void.voided_by_id == buyer.pk
        assert void.content_hash != content_hash(order.pk)
        assert on_order(line_of(order, "B").item)[0] == 0
        assert ProposalEdit.objects.get().edited_by_id == buyer.pk
        with pytest.raises(ProposalChanged):
            approve(order.pk, actor=approver, reason="x", seen_hash=void.content_hash)
        events = AuditEvent.objects.filter(target_id=str(order.pk), actor=buyer)
        voided = events.get(event_type="proposal.approval_voided")
        assert voided.payload == {"from": "approved", "to": "proposed", "approval": void.pk}
        edited = events.get(event_type="proposal.edited").payload
        assert edited["content_hash"] == [void.content_hash, content_hash(order.pk)]
        assert events.filter(event_type="proposal_line.edited").exists()


@EDITS
def test_an_edit_before_any_approval_makes_a_new_revision(
    world: World, tenant: Tenant, order: Proposal, edit: Callable[[Proposal, Any], None]
) -> None:
    with tenant_context(tenant):
        before = content_hash(order.pk)
        edit(order, world.a.users["buyer"])
        order.refresh_from_db()
        assert (order.state, order.revision) == ("proposed", 2)
        assert content_hash(order.pk) != before
        assert not AuditEvent.objects.filter(event_type="proposal.approval_voided").exists()


@EDITS
@pytest.mark.parametrize("state", ["rejected", "expired", "cancelled", "ordered"])
def test_a_final_proposal_cannot_be_edited(
    world: World,
    tenant: Tenant,
    order: Proposal,
    edit: Callable[[Proposal, Any], None],
    state: str,
) -> None:
    with tenant_context(tenant):
        bring_to(world, order, State(state))
        before = content_hash(order.pk)
        with pytest.raises(NotEditable):
            edit(order, world.a.users["buyer"])
        assert content_hash(order.pk) == before


def test_an_edit_that_changes_nothing_keeps_the_approval(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        approve_now(order, world.a.users["approver"])
        edit_proposal(
            order.pk,
            actor=world.a.users["buyer"],
            lines={line_of(order, "A").pk: LineEdit(Decimal("24"), Decimal("2.5"))},
            supplier_id=order.supplier_id,
        )
        order.refresh_from_db()
        assert (order.state, order.revision) == ("approved", 1)
        assert not ProposalEdit.objects.exists()


def test_an_edit_that_does_not_fit_changes_nothing(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    buyer = world.a.users["buyer"]
    with tenant_context(tenant):
        a, b = line_of(order, "A"), line_of(order, "B")
        other = Supplier.objects.get(name="Other")
        nobody = Supplier.objects.create(name="Sells nothing")
        approve_now(order, world.a.users["approver"])
        before = content_hash(order.pk)

        def refused(error: type[Exception], **changes: Any) -> None:
            with pytest.raises(error):
                edit_proposal(order.pk, actor=buyer, **changes)

        refused(InvalidEdit, lines={b.pk + 1: LineEdit(Decimal(1))})
        refused(InvalidEdit, remove=[b.pk + 1])
        refused(InvalidEdit, remove=[a.pk, b.pk])
        refused(InvalidEdit, lines={a.pk: LineEdit(Decimal(1))}, remove=[a.pk])
        refused(InvalidEdit, supplier_id=nobody.pk)
        for bad in ("0", "-1", "1.0001", "NaN"):
            refused(ValidationError, lines={a.pk: LineEdit(quantity=Decimal(bad))})
        for bad in ("-0.01", "1.00001"):
            refused(ValidationError, lines={a.pk: LineEdit(unit_cost=Decimal(bad))})
        Item.objects.filter(pk=b.item_id).update(stock_unit="kg")
        refused(InvalidEdit, supplier_id=other.pk)
        Item.objects.filter(pk=b.item_id).update(stock_unit="bag")
        Supplier.objects.filter(pk=other.pk).update(is_active=False)
        refused(InactiveReference, supplier_id=other.pk)
        SupplierPart.objects.filter(supplier=other, item=a.item).update(is_active=False)
        refused(InvalidEdit, supplier_id=other.pk)

        order.refresh_from_db()
        assert (order.state, order.revision, content_hash(order.pk)) == ("approved", 1, before)
    with tenant_context(world.b.tenant), pytest.raises(Proposal.DoesNotExist):
        edit_proposal(order.pk, actor=world.b.users["buyer"], remove=[a.pk])


def test_a_supplier_has_one_proposal_in_a_run(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        part(make_item("A"), "Other", unit_cost="3.0000")
        part(make_item("B", parts=False), "Other")
        generate(world)
        main, other = Proposal.objects.order_by("supplier__name")
        with pytest.raises(InvalidEdit, match="has a proposal"):
            edit_proposal(main.pk, actor=world.a.users["buyer"], supplier_id=other.supplier_id)


def test_an_edit_runs_the_risk_checks_again(world: World, tenant: Tenant, order: Proposal) -> None:
    """The earlier outcomes stay stored, and only the new ones count."""
    with tenant_context(tenant):
        a, b = line_of(order, "A"), line_of(order, "B")
        first = set(RiskCheck.objects.values_list("pk", flat=True))
        edit_proposal(
            order.pk,
            actor=world.a.users["buyer"],
            lines={a.pk: LineEdit(quantity=Decimal(5000))},
            remove=[b.pk],
        )
        assert first < set(RiskCheck.objects.values_list("pk", flat=True))
    shown = get(world, "riskcheck", proposal=order.pk)
    assert {row["id"] for row in shown}.isdisjoint(first)
    assert {row["line"] for row in shown} == {None, a.pk}
    assert {row["revision"] for row in shown} == {2}
    quantity = next(row for row in shown if row["kind"] == "QUANTITY")
    assert (quantity["severity"], quantity["numbers"]["quantity"]) == ("HIGH", "5000.000")
    body = detail(world, order)
    assert (body["risk_checked"], body["risk_severity"]) == (True, "HIGH")


def test_a_check_that_was_not_run_again_counts_as_missing(
    world: World, tenant: Tenant, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("proposals.edits.check_edited_proposal", lambda *_args: None)
    with tenant_context(tenant):
        edit_quantity(order, world.a.users["buyer"])
    body = detail(world, order)
    assert (body["risk_checked"], body["risk_severity"]) == (False, "HIGH")


# ---- no other way to change them ----------------------------------------------------------------


def test_the_models_refuse_every_direct_write(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        approval = approve_now(order, world.a.users["approver"])
        line = line_of(order, "A")
        line.quantity = Decimal(999)
        for write in (
            lambda: ProposalLine.objects.update(quantity=999),
            lambda: ProposalLine.objects.all_tenants().update(quantity=999),
            lambda: ProposalLine.objects.bulk_update([line], ["quantity"]),
            lambda: ProposalLine.objects.all().delete(),
            lambda: order.lines.update(quantity=999),
            lambda: line.save(),
            lambda: line.save(update_fields=["quantity"]),
            lambda: line.delete(),
            lambda: Proposal.objects.update(supplier=order.supplier_id),
            lambda: Approval.objects.update(content_hash="x"),
            lambda: approval.save(),
            lambda: approval.delete(),
            lambda: Approval.objects.all().delete(),
        ):
            with pytest.raises(DirectWriteForbidden):
                write()
        copy = ProposalLine(
            pk=line.pk,
            proposal=order,
            plan=line.plan,
            item=line.item,
            supplier_part=line.supplier_part,
            item_sku="A",
            item_name="A",
            stock_unit="bag",
            pack_size=1,
            pack_unit="box",
            quantity=999,
            unit_cost=1,
            explanation={},
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            copy.save()
        assert line_of(order, "A").quantity == 24


def raw(sql: str, *params: Any) -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


@pytest.mark.parametrize("state", [s for s in State if s is not State.PROPOSED])
def test_the_database_freezes_the_contents(
    world: World, tenant: Tenant, order: Proposal, state: State
) -> None:
    """Raw SQL, which passes by every check in Python."""
    with tenant_context(tenant):
        bring_to(world, order, state)
        line, other = line_of(order, "A"), Supplier.objects.get(name="Other")
        before = canonical_contents(order.pk)
        for sql, *params in (
            ("UPDATE proposals_proposalline SET quantity = 999 WHERE id = %s", line.pk),
            ("UPDATE proposals_proposalline SET unit_cost = 1 WHERE id = %s", line.pk),
            ("UPDATE proposals_proposalline SET removed_at = %s", timezone.now()),
            (
                "INSERT INTO proposals_proposalline (tenant_id, proposal_id, plan_id, item_id, "
                "supplier_part_id, item_sku, item_name, stock_unit, pack_size, pack_unit, "
                "quantity, unit_cost, explanation) SELECT tenant_id, proposal_id, plan_id, "
                "item_id, supplier_part_id, 'A', 'A', 'bag', 1, 'box', 1, 1, explanation "
                "FROM proposals_proposalline WHERE id = %s",
                line.pk,
            ),
            ("UPDATE proposals_proposal SET supplier_id = %s", other.pk),
            ("UPDATE proposals_proposalline SET stock_unit = %s", "kg"),
            ("UPDATE proposals_proposal SET supplier_name = %s", "x"),
            ("UPDATE proposals_proposal SET currency_code = %s", "USD"),
            ("UPDATE proposals_proposal SET revision = %s", 7),
        ):
            with pytest.raises(IntegrityError, match=FROZEN):
                raw(sql, *params)
        with pytest.raises(IntegrityError, match="never deleted"):
            raw("DELETE FROM proposals_proposalline WHERE id = %s", line.pk)
        assert canonical_contents(order.pk) == before


def test_the_database_refuses_new_contents_together_with_a_new_state(
    tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        other = Supplier.objects.get(name="Other")
        with pytest.raises(IntegrityError, match=FROZEN):
            raw("UPDATE proposals_proposal SET state = 'rejected', supplier_id = %s", other.pk)


@POSTGRES
def test_the_database_wants_the_approval_void_before_the_contents_change(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """Otherwise one transaction could take the approval off, edit, and put it on again."""
    with tenant_context(tenant):
        approve_now(order, world.a.users["approver"])
        for sql in (
            "UPDATE proposals_proposalline SET quantity = 999",
            "UPDATE proposals_proposal SET supplier_name = 'x'",
        ):
            with pytest.raises(IntegrityError, match="only after its approval is void"):
                with transaction.atomic():
                    raw("UPDATE proposals_proposal SET state = 'proposed', approved_at = NULL")
                    raw(sql)


def test_a_removed_line_and_the_origin_of_a_line_never_change(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        a, b = line_of(order, "A"), line_of(order, "B")
        remove_line(order, world.a.users["buyer"])
        with pytest.raises(IntegrityError, match=FROZEN):
            raw("UPDATE proposals_proposalline SET removed_at = NULL WHERE id = %s", a.pk)
        with pytest.raises(IntegrityError, match=FROZEN):
            raw("UPDATE proposals_proposalline SET explanation = '{}' WHERE id = %s", b.pk)


def test_the_database_only_lets_an_approval_be_voided_once(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        approve_now(order, approver)
        with pytest.raises(IntegrityError, match="an approval never changes"):
            raw("UPDATE proposals_approval SET content_hash = 'x'")
        change_state(order.pk, State.PROPOSED, actor=approver)
        with pytest.raises(IntegrityError, match="an approval never changes"):
            raw("UPDATE proposals_approval SET voided_at = NULL, voided_by_id = NULL")
        edit_quantity(order, approver)
        with pytest.raises(DatabaseError, match="never change"):
            raw("UPDATE proposals_proposaledit SET revision = 9")


@POSTGRES
def test_the_database_wants_a_valid_approval_exactly_while_it_is_approved(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    now, approver = timezone.now(), world.a.users["approver"]
    check = "SET CONSTRAINTS ALL IMMEDIATE"  # what a commit does
    with tenant_context(tenant):

        def refused(sql: str, *params: Any) -> None:
            with pytest.raises(IntegrityError, match="exactly while it has a valid approval"):
                with transaction.atomic():
                    raw(sql, *params)
                    raw(check)

        refused("UPDATE proposals_proposal SET state = 'approved', approved_at = %s", now)
        approve_now(order, approver)
        raw(check)
        raw("SET CONSTRAINTS ALL DEFERRED")
        refused("UPDATE proposals_approval SET voided_at = %s, voided_by_id = %s", now, approver.pk)
        refused("UPDATE proposals_proposal SET state = 'proposed', approved_at = NULL")


def test_the_migration_is_not_reversed_over_approvals(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    refuse = import_module("proposals.migrations.0006_approval").refuse_to_lose_records
    apps = MigrationLoader(connection).project_state(("proposals", "0006_approval")).apps
    refuse(apps, None)
    with tenant_context(tenant):
        approve_now(order, world.a.users["approver"])
    with pytest.raises(RuntimeError, match="erase the records of Approval"):
        refuse(apps, None)


# ---- the API ------------------------------------------------------------------------------------


def test_the_proposal_shows_what_a_decision_needs(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    buyer, admin, approver = (world.a.users[r] for r in ("buyer", "admin", "approver"))
    body = detail(world, order, "buyer")
    with tenant_context(tenant):
        assert body["content_hash"] == content_hash(order.pk)
    assert body["created_by"] == {"id": buyer.pk, "email": buyer.email}
    assert (body["editors"], body["approval"], body["state_changed_at"]) == ([], None, None)
    assert (body["revision"], body["replaced_by_run"], body["total"]) == (1, None, "120.00")

    with tenant_context(tenant):
        approve_now(order, approver)
    approval = detail(world, order, "buyer")["approval"]
    assert approval["approved_by"] == {"id": approver.pk, "email": approver.email}
    assert (approval["reason"], approval["voided_at"], approval["voided_by"]) == (
        "no longer needed",
        None,
        None,
    )
    with tenant_context(tenant):
        remove_line(order, admin)
        kept = line_of(order, "B")
        edit_proposal(order.pk, actor=admin, lines={kept.pk: LineEdit(quantity=Decimal(10))})
    body = detail(world, order, "buyer")
    assert body["editors"] == [{"id": admin.pk, "email": admin.email}]
    assert (body["state"], body["revision"], body["line_count"], body["total"]) == (
        "proposed",
        3,
        1,
        "25.00",
    )
    assert body["state_changed_at"] is not None
    assert body["approval"]["voided_by"] == {"id": admin.pk, "email": admin.email}
    (row,) = get(world, "proposal")
    assert (row["line_count"], row["total"], row["revision"]) == (1, "25.00", 3)
    (line,) = get(world, "proposalline", proposal=order.pk)
    assert (line["item_sku"], line["quantity"], line["proposal_revision"]) == ("B", "10.000", 3)


def test_a_cancelled_proposal_names_the_run_that_replaced_it(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        forecast_run(world.a.users["buyer"])
        run = generate(world).json()
    body = detail(world, order)
    assert (body["state"], body["replaced_by_run"]) == ("cancelled", run["id"])


def test_an_edit_while_the_proposal_is_read_makes_its_hash_the_old_one(
    world: World, tenant: Tenant, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New contents with the old hash cannot be approved. Old contents with the new hash could."""

    def hash_then_edit(proposal_id: int) -> str:
        seen = content_hash(proposal_id)
        edit_quantity(order, world.a.users["admin"])
        return seen

    monkeypatch.setattr("proposals.views.content_hash", hash_then_edit)
    body = detail(world, order)
    with tenant_context(tenant):
        assert body["revision"] == 2
        assert body["content_hash"] != content_hash(order.pk)


# ---- two at the same moment ---------------------------------------------------------------------


@POSTGRES
@pytest.mark.parametrize("by", ["the service", "raw SQL"])
def test_a_change_waits_for_an_approval_that_is_under_way(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The approval has compared the hash and not committed yet. The service then voids it, and a
    raw write of a line is refused."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    user = member(User.objects.create_user("race@example.com", PASSWORD), tenant, "buyer").user
    approver = an_approver(tenant)
    with tenant_context(tenant):
        forecast_run(user)
        make_item("A")
        services.generate(user)
        order = Proposal.objects.get()
        line = line_of(order, "A")
        seen = content_hash(order.pk)
    errors: list[Exception] = []

    def change() -> None:
        try:
            with tenant_context(tenant):
                if by == "the service":
                    edit_proposal(order.pk, actor=user, lines={line.pk: MORE})
                else:
                    raw("UPDATE proposals_proposalline SET quantity = 36")
        except Exception as exc:  # noqa: BLE001 (checked below)
            errors.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=change)

    def change_state_later(*args: Any, **kwargs: Any) -> Proposal:
        thread.start()
        thread.join(0.5)
        assert thread.is_alive()  # it waits
        return change_state(*args, **kwargs)

    monkeypatch.setattr("proposals.approvals.change_state", change_state_later)
    with tenant_context(tenant):
        approve(order.pk, actor=approver, reason="x", seen_hash=seen)
        thread.join(30)
        assert not thread.is_alive()
        order.refresh_from_db()
        approval = Approval.objects.get()
        if by == "the service":
            assert errors == []
            assert (order.state, order.revision) == ("proposed", 2)
            assert approval.voided_at is not None
        else:
            (error,) = errors
            assert FROZEN in str(error)
            assert (order.state, approval.voided_at) == ("approved", None)
            assert content_hash(order.pk) == seen
