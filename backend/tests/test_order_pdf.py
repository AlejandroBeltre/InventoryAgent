"""S5-08 (FR-F7): the PDF of an approved order, marking it as ordered, and the purchases that name
it."""

from __future__ import annotations

import io
import re
import threading
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from accounts.models import User
from audit.models import AuditEvent
from catalog.models import Item, Location, Supplier, SupplierPart
from django.conf import settings
from django.core import mail
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone, translation
from history.models import Purchase
from proposals import pdf, services
from proposals.contents import content_hash
from proposals.decisions import OrderRefusal, Refused, cancel_proposal, mark_ordered
from proposals.documents import order_pdf
from proposals.edits import LineEdit, edit_proposal
from proposals.models import (
    ItemPlan,
    OrderDocument,
    Placement,
    Proposal,
    ProposalLine,
    ProposalRun,
    State,
)
from proposals.positions import read_positions
from proposals.spending import read_spending
from proposals.states import change_state
from pypdf import PdfReader
from tenants.context import tenant_context
from tenants.models import Tenant, TenantQuerySet

from tests.dates import today
from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa
from tests.test_proposal_decisions import POSTGRES, answer, detail, post
from tests.test_proposal_states import a_proposal, approve_now, move, plan_of_run
from tests.test_proposals import add_forecast, forecast_run, generate, get, make_item, tenant

__all__ = ["tenant"]  # the fixture

DAY = timedelta(days=1)
REFERENCE = "PO-2026/0457"


@pytest.fixture(autouse=True)
def folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    # Not the `settings` fixture, with which transactional_audit_db refuses to run.
    monkeypatch.setattr(settings, "ORDER_PDF_DIR", str(tmp_path / "pdfs"))
    return tmp_path / "pdfs"


@pytest.fixture
def order(world: World, tenant: Tenant) -> Proposal:
    """24 of A from Main, made by the buyer and approved by the approver."""
    with tenant_context(tenant):
        return a_proposal(world, State.APPROVED)


def get_pdf(order: Proposal, user: User, language: str = "en") -> Any:
    url = reverse("proposals:proposal-pdf", args=[order.pk])
    return World.client_for(user).get(url, HTTP_ACCEPT_LANGUAGE=language)


def text_of(content: bytes) -> str:
    pages = [page.extract_text() for page in PdfReader(io.BytesIO(content)).pages]
    return re.sub(r"\s+", " ", " ".join(pages))


def mark(order: Proposal, user: User, **changes: Any) -> Any:
    body = {"order_reference": REFERENCE, "content_hash": detail(order, user)["content_hash"]}
    return post("mark-ordered", order.pk, user, {**body, **changes})


def cancel(order: Proposal, actor: User) -> None:
    order.refresh_from_db()
    cancel_proposal(
        order.pk,
        actor=actor,
        check_mfa=lambda: None,
        reason="x",
        seen_hash=content_hash(order.pk),
        seen_state=order.state,
    )


def files(folder: Path) -> list[Path]:
    return sorted(path for path in folder.rglob("*") if path.is_file())


# ---- the PDF ------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["viewer", "buyer", "approver", "admin"])
def test_everybody_prints_an_approved_order(world: World, order: Proposal, role: str) -> None:
    response = get_pdf(order, world.a.users[role])
    assert response.status_code == 200, response.content
    assert response["Content-Type"] == "application/pdf"
    name = f'attachment; filename="purchase-order-{order.pk}.pdf"'
    assert response["Content-Disposition"] == name
    assert response["Cache-Control"] == "no-store"
    with tenant_context(order.tenant):
        line = order.lines.get()
    text = text_of(response.content)
    for part in (
        f"Purchase order {order.pk}",
        order.tenant.name,
        "Supplier Main",
        "Status Approved",
        line.item_sku,
        line.item_name,
        "24 bags",
        pdf._money(line.unit_cost),
        pdf._money(line.amount),
        "check its status in the system",
        "Page 1 of 1",
    ):
        assert part in text, (part, text)
    # A buyer may give it to the supplier: no person, no reason of the approval.
    assert "@" not in text and "no longer needed" not in text


def test_it_is_in_the_language_of_the_reader(world: World, order: Proposal) -> None:
    response = get_pdf(order, world.a.users["viewer"], "es")
    assert f"orden-de-compra-{order.pk}.pdf" in response["Content-Disposition"]
    text = text_of(response.content)
    for part in ("Orden de compra", "Proveedor", "Aprobada", "Cantidad", "24 bolsas", "Página 1"):
        assert part in text, (part, text)


def test_it_is_made_once_for_each_language_and_state(
    world: World, order: Proposal, folder: Path
) -> None:
    viewer, buyer = world.a.users["viewer"], world.a.users["buyer"]
    first = get_pdf(order, viewer).content
    assert get_pdf(order, buyer).content == first
    assert get_pdf(order, buyer, "es").content != first
    assert len(files(folder)) == 2
    assert mark(order, buyer).status_code == 200
    placed = get_pdf(order, viewer).content
    assert "Status Ordered" in text_of(placed) and REFERENCE in text_of(placed)
    assert len(files(folder)) == 3
    with tenant_context(order.tenant):
        document = OrderDocument.objects.first()
        assert document is not None
        assert (folder / document.file_name).read_bytes() == first
        event = AuditEvent.objects.filter(event_type="proposal.pdf_created").earliest("pk")
        assert event.actor_id == viewer.pk
        assert event.payload["sha256"] == document.sha256
        assert event.payload["replaces"] is None
        assert AuditEvent.objects.filter(event_type="proposal.pdf_created").count() == 3


@pytest.mark.parametrize("state", [State.PROPOSED, State.REJECTED, State.EXPIRED, State.CANCELLED])
def test_nothing_else_has_a_pdf(world: World, tenant: Tenant, state: State, folder: Path) -> None:
    with tenant_context(tenant):
        order = a_proposal(world, state)
    viewer = world.a.users["viewer"]
    assert detail(order, viewer)["pdf_refusal"] == "proposal_not_approved"
    assert answer(get_pdf(order, viewer)) == (409, "proposal_not_approved")
    assert not folder.exists()


def test_a_cancelled_order_has_no_pdf_any_more(world: World, order: Proposal) -> None:
    viewer = world.a.users["viewer"]
    assert get_pdf(order, viewer).status_code == 200
    with tenant_context(order.tenant):
        cancel(order, world.a.users["buyer"])
    assert answer(get_pdf(order, viewer)) == (409, "proposal_not_approved")


def test_an_edit_and_a_new_approval_make_another_pdf(world: World, order: Proposal) -> None:
    viewer = world.a.users["viewer"]
    assert "24 bags" in text_of(get_pdf(order, viewer).content)
    with tenant_context(order.tenant):
        line = order.lines.get()
        changed = {line.pk: LineEdit(quantity=Decimal("36.5"))}
        edit_proposal(order.pk, actor=world.a.users["admin"], lines=changed)
        assert answer(get_pdf(order, viewer)) == (409, "proposal_not_approved")
        approve_now(order, world.a.users["approver"])
    text = text_of(get_pdf(order, viewer).content)
    assert "36.5 bags" in text and "24 bags" not in text


def test_it_prints_the_frozen_names_and_not_the_catalog(world: World, order: Proposal) -> None:
    with tenant_context(order.tenant):
        name = order.lines.get().item_name
        Item.objects.filter(sku="A").update(name="Renamed item", sku="Z9")
        Supplier.objects.filter(name="Main").update(name="Renamed supplier")
    text = text_of(get_pdf(order, world.a.users["viewer"]).content)
    assert name in text and "Main" in text and "Renamed" not in text


@pytest.mark.parametrize("damage", [lambda path: path.unlink(), lambda path: path.write_bytes(b"")])
def test_a_lost_or_changed_file_is_never_served(
    world: World,
    order: Proposal,
    folder: Path,
    damage: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    viewer = world.a.users["viewer"]
    get_pdf(order, viewer)
    damage(files(folder)[0])
    response = get_pdf(order, viewer)
    assert "24 bags" in text_of(response.content)
    assert "of an order" in caplog.text
    assert get_pdf(order, viewer).content == response.content
    with tenant_context(order.tenant):
        old, new = OrderDocument.objects.order_by("pk")
        event = AuditEvent.objects.filter(event_type="proposal.pdf_created").latest("pk")
        assert (event.payload["document"], event.payload["replaces"]) == (new.pk, old.pk)


@pytest.mark.parametrize("where", ["", "a file"])
def test_a_disk_error_is_an_error(
    world: World,
    order: Proposal,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    where: str,
) -> None:
    if where:
        (tmp_path / where).write_text("x")
    monkeypatch.setattr(settings, "ORDER_PDF_DIR", str(tmp_path / where) if where else "")
    assert answer(get_pdf(order, world.a.users["viewer"])) == (503, "order_pdf_unavailable")
    with tenant_context(order.tenant):
        assert not OrderDocument.objects.exists()


def a_printed_order(**changes: Any) -> pdf.PrintedOrder:
    now = timezone.now()
    line = pdf.PrintedLine(
        "S", "N", "bag", Decimal(10), "box", Decimal(20), Decimal(3), Decimal(60)
    )
    values = {
        "number": 7,
        "buyer": "Buyer",
        "supplier": "Seller",
        "currency": "DOP",
        "approved_at": now,
        "content_hash": "1:abc",
        "order_reference": None,
        "placed_at": None,
        "created_at": now,
        "lines": [line],
        **changes,
    }
    return pdf.PrintedOrder(**values)


def test_text_is_printed_as_it_is_and_never_read_as_markup() -> None:
    supplier = "<img src='/etc/passwd'/> <b>Ñandú</b> & Hijos 中"
    text = text_of(pdf.render(a_printed_order(supplier=supplier)))
    assert "<img src='/etc/passwd'/> <b>Ñandú</b> & Hijos [U+4E2D]" in text


def test_a_long_order_has_every_line_and_its_total() -> None:
    lines = [
        pdf.PrintedLine(
            f"SKU-{number}" if number else "X" * 100,
            "word " * 40,
            "kg",
            Decimal("2.500"),
            "box",
            Decimal("0.001") if number % 2 else Decimal("5.000"),
            Decimal("1.2345"),
            Decimal("1.10"),
        )
        for number in range(120)
    ]
    order = a_printed_order(lines=lines, currency=None)
    content = pdf.render(order)
    text = text_of(content)
    assert all(f"SKU-{number} " in text for number in range(1, 120))
    count = len(PdfReader(io.BytesIO(content)).pages)
    assert count > 3 and f"Page {count} of {count}" in text
    assert "Total 132.00" in text and "Not set" in text and "1.2345" in text
    assert "2 × 2.5 kilograms per box" in text
    assert pdf.render(order) == content


# ---- marking as ordered -------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_a_buyer_marks_it_as_ordered_with_the_reference(
    world: World, order: Proposal, role: str
) -> None:
    user = world.a.users[role]
    shown = detail(order, user)
    assert (shown["mark_ordered_refusal"], shown["pdf_refusal"], shown["placement"]) == (None,) * 3
    response = mark(order, user)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["state"] == "ordered"
    assert body["mark_ordered_refusal"] == "proposal_already_ordered"
    assert body["placement"] == {
        "order_reference": REFERENCE,
        "placed_by": {"id": user.pk, "email": user.email},
        "placed_at": body["placement"]["placed_at"],
    }
    assert (body["approval"]["voided_at"], body["content_hash"]) == (None, shown["content_hash"])
    assert answer(mark(order, user)) == (409, "proposal_already_ordered")
    with tenant_context(order.tenant):
        event = AuditEvent.objects.get(event_type="proposal.ordered")
        assert event.actor_id == user.pk
        assert event.payload == {
            "from": "approved",
            "to": "ordered",
            "order_reference": REFERENCE,
            "placement": Placement.objects.get().pk,
            "approval": body["approval"]["id"],
            "content_hash": shown["content_hash"],
        }
    assert not mail.outbox  # nobody is contacted


@pytest.mark.parametrize("role", ["viewer", "approver"])
def test_other_roles_do_not_mark(world: World, order: Proposal, role: str) -> None:
    user = world.a.users[role]
    enable_mfa(user)
    assert detail(order, user)["mark_ordered_refusal"] == "role"
    assert answer(mark(order, user)) == (403, "permission_denied")
    with tenant_context(order.tenant):
        order.refresh_from_db()
        assert order.state == State.APPROVED and not Placement.objects.exists()


@pytest.mark.parametrize("state", [State.PROPOSED, State.REJECTED, State.EXPIRED, State.CANCELLED])
def test_only_an_approved_one_is_marked(world: World, tenant: Tenant, state: State) -> None:
    with tenant_context(tenant):
        order = a_proposal(world, state)
    assert answer(mark(order, world.a.users["buyer"])) == (409, "proposal_not_approved")
    with tenant_context(tenant):
        order.refresh_from_db()
        assert order.state == state and not Placement.objects.exists()


@pytest.mark.parametrize("reference", ["", "   ", " x", "x" * 101, "a\nb", 5, None])
def test_the_reference_is_a_text(world: World, order: Proposal, reference: Any) -> None:
    response = mark(order, world.a.users["buyer"], order_reference=reference)
    assert response.status_code == 400 and "order_reference" in response.content.decode()


def test_other_contents_than_those_seen_are_not_marked(world: World, order: Proposal) -> None:
    buyer = world.a.users["buyer"]
    assert answer(mark(order, buyer, content_hash="1:other")) == (409, "proposal_changed")


def test_another_tenants_order_is_like_a_missing_one(world: World, order: Proposal) -> None:
    stranger = world.b.users["admin"]
    body = {"order_reference": "x", "content_hash": "x"}
    marked = [post("mark-ordered", pk, stranger, body) for pk in (order.pk, 10**9)]
    client = World.client_for(stranger)
    printed = [client.get(reverse("proposals:proposal-pdf", args=[pk])) for pk in (order.pk, 10**9)]
    for foreign, missing in (marked, printed):
        assert answer(foreign) == (404, "not_found")
        assert foreign.content == missing.content


def test_a_placement_never_changes(world: World, order: Proposal) -> None:
    assert mark(order, world.a.users["buyer"]).status_code == 200
    get_pdf(order, world.a.users["buyer"])
    with tenant_context(order.tenant):
        for model, column in ((Placement, "order_reference"), (OrderDocument, "sha256")):
            rows: Any = model._base_manager.filter(proposal=order)
            with pytest.raises(IntegrityError), transaction.atomic():
                TenantQuerySet.update(rows, **{column: "other"})


@POSTGRES
def test_two_people_mark_it_at_the_same_moment(transactional_audit_db: None) -> None:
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
        seen = content_hash(order.pk)
    results: list[object] = []

    def run(actor: User) -> None:
        try:
            with tenant_context(tenant):
                mark_ordered(order.pk, actor=actor, order_reference=actor.email, seen_hash=seen)
            results.append("ordered")
        except Refused as exc:
            results.append(exc.reason)
        finally:
            connection.close()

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
    assert set(results) == {"ordered", OrderRefusal.ALREADY_ORDERED}
    with tenant_context(tenant):
        assert Placement.objects.count() == 1


@POSTGRES
def test_a_first_pdf_does_not_wait_for_ever_and_a_stored_one_not_at_all(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("proposals.decisions.LOCK_TIMEOUT", 200)
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer, approver = [
        member(User.objects.create_user(f"{role}@example.com", PASSWORD), tenant, role).user
        for role in ("buyer", "approver")
    ]
    with tenant_context(tenant):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        order = Proposal.objects.get()
        approve_now(order, approver)
    results: list[tuple[int, str]] = []

    def run() -> None:
        try:
            response = get_pdf(order, buyer)
            busy = response.status_code == 409 and response.json()["code"] == "proposal_busy"
            results.append((response.status_code, "busy" if busy else ""))
        finally:
            connection.close()

    for _attempt in range(2):
        thread = threading.Thread(target=run)
        with tenant_context(tenant), transaction.atomic():
            Proposal.objects.select_for_update(no_key=True).get(pk=order.pk)
            thread.start()
            thread.join(20)
        get_pdf(order, buyer)  # it is stored now
    assert results == [(409, "busy"), (200, "")]


# ---- a deactivation after the approval (a default that the owner has not confirmed) -------------


@pytest.mark.parametrize("model", [Supplier, Item, SupplierPart])
def test_a_deactivation_stops_an_approved_order_until_it_is_active_again(
    world: World, order: Proposal, model: Any
) -> None:
    buyer = world.a.users["buyer"]
    with tenant_context(order.tenant):
        line = order.lines.get()
        pk = {Supplier: order.supplier_id, Item: line.item_id}.get(model, line.supplier_part_id)
        model.objects.filter(pk=pk).update(is_active=False)
    shown = detail(order, buyer)
    assert (shown["mark_ordered_refusal"], shown["pdf_refusal"]) == ("proposal_inactive",) * 2
    assert answer(mark(order, buyer)) == (409, "proposal_inactive")
    assert answer(get_pdf(order, buyer)) == (409, "proposal_inactive")
    with tenant_context(order.tenant):
        model.objects.filter(pk=pk).update(is_active=True)
    assert get_pdf(order, buyer).status_code == 200
    assert mark(order, buyer).status_code == 200


def test_an_order_that_was_placed_is_printed_after_a_deactivation(
    world: World, order: Proposal
) -> None:
    buyer = world.a.users["buyer"]
    assert mark(order, buyer).status_code == 200
    with tenant_context(order.tenant):
        Supplier.objects.update(is_active=False)
    assert detail(order, buyer)["pdf_refusal"] is None
    assert get_pdf(order, buyer).status_code == 200


# ---- purchases that name their order ------------------------------------------------------------


def record(
    world: World, order: Proposal, quantity: Any, *, named: bool = True, **changes: Any
) -> Any:
    with tenant_context(order.tenant):
        body = {
            "supplier": order.supplier_id,
            "item": order.lines.get().item_id,
            "use_default_location": True,
            "ordered_date": today().isoformat(),
            "quantity": str(quantity),
            "unit_cost": "2.0000",
            **({"proposal": order.pk} if named else {}),
            **changes,
        }
    client = World.client_for(world.a.users["buyer"])
    return client.post(reverse("history:purchase-list"), body, format="json")


def second_order(world: World, first: Proposal) -> Proposal:
    """The same contents again, approved, as if a later generation had made it."""
    line = first.lines.get()
    run = ProposalRun.objects.get(pk=first.run_id)
    forecast_run = run.forecast_run
    forecast_run.pk = None
    forecast_run._state.adding = True
    forecast_run.save()
    run.pk, run._state.adding, run.forecast_run = None, True, forecast_run
    run.save()
    plan = ItemPlan.objects.get(pk=line.plan_id)
    plan.pk, plan._state.adding, plan.run = None, True, run
    plan.save()
    proposal = Proposal.objects.create(
        run=run,
        supplier=first.supplier,
        supplier_name=first.supplier_name,
        currency_code=first.currency_code,
        created_by=first.created_by,
        expires_at=first.expires_at,
    )
    values = {
        field.name: getattr(line, field.name)
        for field in ProposalLine._meta.concrete_fields
        if field.name not in ("id", "proposal", "plan")
    }
    ProposalLine.objects.create(proposal=proposal, plan=plan, **values)
    return move(world, proposal, State.APPROVED)


def position(order: Proposal) -> Any:
    """(on order, the approved part of it that no purchase records, the proposals of that part)"""
    item = order.lines.get().item_id
    location = Location.objects.get(is_default=True)
    found = read_positions([item], location_id=location.pk, as_of=today())[item]
    return found.on_order, found.approved_open, found.open_proposals


def spent(order: Proposal) -> Any:
    """The open amount of the order in the budget and split order checks."""
    rows = [row for row in read_spending(today()) if row.proposal_id == order.pk]
    return rows[0].amount if rows else None


def test_a_purchase_records_the_order_it_names_up_to_its_quantity(
    world: World, order: Proposal
) -> None:
    with tenant_context(order.tenant):
        assert position(order) == (24, 24, (order.pk,))
    response = record(world, order, 10, received_date=today().isoformat())
    assert response.status_code == 201, response.content
    assert response.json()["proposal"] == order.pk
    with tenant_context(order.tenant):
        assert position(order) == (14, 14, (order.pk,))
        assert spent(order) == 60 - 20  # at 2.00 where 2.50 was approved
        record(world, order, 20)
        assert position(order) == (20, 0, ())  # the purchase itself, which is not received
        assert spent(order) is None


def move_back(table: str, column: str, days: int) -> None:
    """The database refuses it otherwise."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            f"UPDATE {table} SET {column} = {column} - make_interval(days => %s)",  # noqa: S608
            [days],
        )
        cursor.execute("SET LOCAL session_replication_role = origin")


@pytest.mark.parametrize(
    ("quantity", "cost", "units", "money"),
    [
        (24, "0", 0, 60),  # a free or cheap purchase frees no budget
        (24, "0.5", 0, 48),
        (24, "2.5", 0, None),
        (24, "9", 0, None),
        (4, "12", 20, 50),  # a dear one covers no units that were not bought
    ],
)
def test_what_a_purchase_leaves_open_of_the_order_it_names(
    world: World, order: Proposal, quantity: int, cost: str, units: int, money: int | None
) -> None:
    changes: dict[str, Any] = {"unit_cost": cost, "received_date": today().isoformat()}
    assert record(world, order, quantity, **changes).status_code == 201
    with tenant_context(order.tenant):
        assert order.lines.get().amount == 60
        assert position(order)[0] == units
        assert spent(order) == money


@POSTGRES
def test_a_purchase_from_before_the_approval_or_after_the_cancellation_cannot_name_the_order(
    world: World, order: Proposal
) -> None:
    client = World.client_for(world.a.users["buyer"])
    early = record(world, order, 24, ordered_date="2020-01-01", received_date="2020-01-02")
    assert early.status_code == 400
    assert "proposal_date_mismatch" in early.content.decode()
    fits = record(world, order, 24).json()
    url = reverse("history:purchase-detail", args=[fits["id"]])
    moved = client.patch(url, {"ordered_date": "2020-01-01"}, format="json")
    assert moved.status_code == 400 and "proposal_date_mismatch" in moved.content.decode()
    with tenant_context(order.tenant):
        # An order that is edited and approved again keeps the purchases of the first approval.
        move_back("proposals_approval", "approved_at", 9)
        lines = {order.lines.get().pk: LineEdit(quantity=Decimal(30))}
        edit_proposal(order.pk, actor=world.a.users["buyer"], lines=lines)
        approve_now(order, world.a.users["approver"])
        day = (timezone.now() - 10 * DAY).date().isoformat()
    assert client.patch(url, {"ordered_date": day}, format="json").status_code == 200
    with tenant_context(order.tenant):
        cancel(order, world.a.users["buyer"])
        move_back("proposals_cancellation", "cancelled_at", 5)
    late = record(world, order, 24)
    assert late.status_code == 400 and "proposal_date_mismatch" in late.content.decode()


def test_a_purchase_settles_no_other_order_than_the_one_it_names(
    world: World, order: Proposal
) -> None:
    with tenant_context(order.tenant):
        other = second_order(world, order)
        record(world, other, 24, unit_cost="2.5", received_date=today().isoformat())
        # Without its name the oldest order would be the recorded one.
        assert position(order) == (24, 24, (order.pk,))
        assert spent(order) is not None and spent(other) is None


@pytest.mark.parametrize("named", [True, False])
def test_cancelling_a_delivered_order_hides_no_other_order(
    world: World, order: Proposal, named: bool
) -> None:
    buyer = world.a.users["buyer"]
    with tenant_context(order.tenant):
        record(world, order, 24, named=named, received_date=today().isoformat())
        other = second_order(world, order)
        assert position(order) == (24, 24, (other.pk,))
        before = spent(other)
        cancel(order, buyer)
        assert position(order) == (24, 24, (other.pk,))
        assert spent(other) == before is not None


@pytest.mark.parametrize(("named", "left"), [(True, 0), (False, 24)])
def test_the_purchase_of_a_cancelled_order_is_not_on_order_when_it_names_it(
    world: World, order: Proposal, named: bool, left: int
) -> None:
    """Without the name nobody can tell that the purchase belongs to the cancelled order."""
    with tenant_context(order.tenant):
        record(world, order, 24, named=named)
        cancel(order, world.a.users["buyer"])
        assert position(order) == (left, 0, ())
        assert sum(row.amount for row in read_spending(today())) == 48  # the purchase still counts


def test_a_cancelled_order_takes_only_its_own_quantity_from_what_is_on_order(
    world: World, order: Proposal
) -> None:
    with tenant_context(order.tenant):
        cancel(order, world.a.users["buyer"])
        assert record(world, order, 1000).status_code == 201
        assert position(order) == (976, 0, ())
        record(world, order, 5)
        assert position(order) == (981, 0, ())


@POSTGRES
def test_a_purchase_from_after_the_cancellation_stays_on_order(
    world: World, order: Proposal
) -> None:
    with tenant_context(order.tenant):
        record(world, order, 24)
        cancel(order, world.a.users["buyer"])
        assert position(order) == (0, 0, ())
        move_back("proposals_cancellation", "cancelled_at", 5)
        assert position(order) == (24, 0, ())


def test_a_replaced_order_keeps_its_purchase_on_order(world: World, order: Proposal) -> None:
    """An edit makes it wait again and a generation replaces it: nobody cancelled the purchase."""
    buyer = world.a.users["buyer"]
    with tenant_context(order.tenant):
        record(world, order, 24)
        line = order.lines.get().pk
        edit_proposal(order.pk, actor=buyer, lines={line: LineEdit(quantity=Decimal(30))})
        change_state(order.pk, State.CANCELLED, actor=buyer)
        assert position(order) == (24, 0, ())


def test_a_purchase_after_the_cancellation_records_the_next_order(
    world: World, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tenant_context(order.tenant):
        with monkeypatch.context() as patch:
            now = timezone.now()
            patch.setattr("proposals.decisions.timezone.now", lambda: now - 3 * DAY)
            cancel(order, world.a.users["buyer"])
        other = second_order(world, order)
        assert position(other) == (24, 24, (other.pk,))
        record(world, other, 24, named=False)
        assert position(other) == (24, 0, ())
        assert spent(other) is None or spent(other) < 24 * other.lines.get().unit_cost


def test_a_purchase_names_only_an_order_that_it_fits(world: World, order: Proposal) -> None:
    with tenant_context(order.tenant):
        waiting = order
        supplier = Supplier.objects.create(name="Else")
        item = Item.objects.create(sku="B", name="B", stock_unit="unit")
    for changes in ({"supplier": supplier.pk}, {"item": item.pk}):
        response = record(world, waiting, 5, **changes)
        assert response.status_code == 400
        assert "proposal_mismatch" in response.content.decode(), response.content
    with tenant_context(order.tenant):
        edit_proposal(
            order.pk,
            actor=world.a.users["admin"],
            lines={order.lines.get().pk: LineEdit(quantity=Decimal(30))},
        )  # it waits for a decision again
    assert record(world, order, 5).status_code == 400


def test_an_old_link_does_not_stop_a_received_date(world: World, order: Proposal) -> None:
    purchase = record(world, order, 24).json()["id"]
    with tenant_context(order.tenant):
        edit_proposal(
            order.pk,
            actor=world.a.users["admin"],
            lines={order.lines.get().pk: LineEdit(quantity=Decimal(30))},
        )
    client = World.client_for(world.a.users["buyer"])
    url = reverse("history:purchase-detail", args=[purchase])
    response = client.patch(url, {"received_date": today().isoformat()}, format="json")
    assert response.status_code == 200, response.content
    response = client.patch(url, {"proposal": None}, format="json")
    assert response.status_code == 200 and response.json()["proposal"] is None
    with tenant_context(order.tenant):
        assert Purchase.objects.get().proposal_id is None


def test_the_plan_says_which_orders_hold_back_the_next(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        item = Item.objects.get(sku="A")
        run = forecast_run(world.a.users["buyer"])
        add_forecast(item)
        assert generate(world).status_code == 201
        plan = plan_of_run(item, run)
    (shown,) = [row for row in get(world, "itemplan") if row["id"] == plan.pk]
    assert shown["inputs"]["on_order"] == shown["inputs"]["on_order_approved"] == "24.000"
    assert shown["inputs"]["open_proposals"] == [order.pk]


def test_the_database_asks_for_the_record_of_an_ordered_proposal(
    world: World, order: Proposal
) -> None:
    buyer = world.a.users["buyer"]
    with tenant_context(order.tenant):
        with pytest.raises(IntegrityError, match="only with a record"), transaction.atomic():
            change_state(order.pk, State.ORDERED, actor=buyer)
        order.refresh_from_db()
        assert order.state == "approved"


def test_the_longest_texts_can_be_printed() -> None:
    now = timezone.now()
    odd = "\u4e2d"  # the font does not have it, so each one is printed as eight characters
    line = pdf.PrintedLine(
        odd * 100, odd * 255, "bag", Decimal(12), "box", Decimal(24), Decimal(2), Decimal(48)
    )
    content = pdf.render(
        pdf.PrintedOrder(
            number=1,
            buyer=odd * 255,
            supplier=odd * 255,
            currency="USD",
            approved_at=now,
            content_hash="x" * 64,
            order_reference=odd * 100,
            placed_at=now,
            created_at=now,
            lines=[line, line],
        )
    )
    text = text_of(content)
    assert len(PdfReader(io.BytesIO(content)).pages) > 1 and "Total" in text


def test_the_functions_check_too(world: World, order: Proposal) -> None:
    with tenant_context(order.tenant), pytest.raises(ValueError, match="reference"):
        mark_ordered(order.pk, actor=world.a.users["buyer"], order_reference=" ", seen_hash="x")
    with tenant_context(order.tenant), translation.override("es"):
        assert "Orden de compra" in text_of(order_pdf(order.pk, world.a.users["buyer"]))
