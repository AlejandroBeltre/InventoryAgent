"""S6-06 (FR-H1): the connector contract on the in-memory ERP, the canonical schema, and the draft
requisition of an approved order."""

from __future__ import annotations

import ast
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from audit.models import AuditEvent
from catalog.models import Category, Item, Location, Supplier
from catalog.quantities import QUANTITY_MAX
from connectors.interface import Connector, IdempotencyConflict
from connectors.requisitions import NotSendable, draft_requisition, idempotency_key
from connectors.schema import (
    DraftRequisition,
    InvalidRecord,
    RequisitionReceipt,
)
from proposals.contents import content_hash
from proposals.models import Approval, Proposal, State
from proposals.states import ApprovalMismatch
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.connector_contract import (
    ITEMS,
    PURCHASES,
    SALES,
    STOCK,
    ConnectorContract,
    Contents,
    Erp,
    a_draft,
    public_names,
)
from tests.connector_fake import InMemoryConnector, InMemoryErp
from tests.harness.world import World
from tests.test_proposal_states import a_proposal
from tests.test_proposals import tenant

__all__ = ["tenant"]  # the fixture

BACKEND = Path(__file__).resolve().parents[1]


class TestInMemoryConnector(ConnectorContract):
    @pytest.fixture
    def erp(self) -> Erp:
        return InMemoryErp()


# ---- the contract finds connectors that break it ------------------------------------------------


class ForgetsTheKey(InMemoryConnector):
    def create_draft_requisition(self, draft: DraftRequisition) -> RequisitionReceipt:
        return super().create_draft_requisition(replace(draft, idempotency_key=uuid4()))


class HidesTheConflict(InMemoryConnector):
    def create_draft_requisition(self, draft: DraftRequisition) -> RequisitionReceipt:
        try:
            return super().create_draft_requisition(draft)
        except IdempotencyConflict:
            stored = self._erp.by_key[draft.idempotency_key]
            return super().create_draft_requisition(stored.draft)


class ChecksWithoutALock(InMemoryConnector):
    def create_draft_requisition(self, draft: DraftRequisition) -> RequisitionReceipt:
        self._erp.lock = nullcontext()  # type: ignore[assignment]
        return super().create_draft_requisition(draft)


class Releases(InMemoryConnector):
    def create_draft_requisition(self, draft: DraftRequisition) -> RequisitionReceipt:
        receipt = super().create_draft_requisition(draft)
        by_key = self._erp.by_key
        by_key[draft.idempotency_key] = replace(by_key[draft.idempotency_key], is_draft=False)
        return receipt


class CanSubmit(InMemoryConnector):
    def submit(self) -> None: ...


class EndsEarly(InMemoryConnector):
    def _read(self, rows: Any) -> Any:
        rows = list(rows)
        return iter(rows[:1] if self._erp.reads_break else rows)


@pytest.mark.parametrize(
    ("broken", "test"),
    [
        (ForgetsTheKey, "test_the_same_key_makes_one_requisition"),
        (ForgetsTheKey, "test_a_lost_answer_is_repaired_by_the_same_call"),
        (ChecksWithoutALock, "test_calls_at_the_same_time_make_one_requisition"),
        (Releases, "test_a_requisition_is_stored_as_it_was_given_and_as_a_draft"),
        (CanSubmit, "test_it_can_do_nothing_else"),
        (EndsEarly, "test_a_read_that_stops_half_way_raises"),
    ],
)
def test_the_contract_fails_for_a_broken_connector(
    monkeypatch: pytest.MonkeyPatch, broken: type[InMemoryConnector], test: str
) -> None:
    erp = InMemoryErp()
    erp.fill(Contents(ITEMS, STOCK, SALES, PURCHASES))
    getattr(ConnectorContract(), test)(erp)
    erp = InMemoryErp()
    erp.fill(Contents(ITEMS, STOCK, SALES, PURCHASES))
    monkeypatch.setattr(erp, "connector", lambda: broken(erp))
    with pytest.raises((AssertionError, pytest.fail.Exception)):
        getattr(ConnectorContract(), test)(erp)


def test_the_contract_fails_for_a_hidden_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    erp = InMemoryErp()
    monkeypatch.setattr(erp, "connector", lambda: HidesTheConflict(erp))
    with pytest.raises(pytest.fail.Exception):
        ConnectorContract().test_the_same_key_with_other_contents_is_a_conflict(erp, "quantity")


# ---- the interface ------------------------------------------------------------------------------


def test_the_only_write_is_a_draft() -> None:
    """A new method is a decision of the owner: the system never places an order."""
    assert public_names(Connector) == {
        "read_items",
        "read_stock",
        "read_sales",
        "read_purchases",
        "create_draft_requisition",
    }


def test_no_connector_ships_and_the_application_does_not_import_them() -> None:
    importing = set()
    for path in BACKEND.rglob("*.py"):
        name = path.relative_to(BACKEND).as_posix()
        if name.startswith(("tests/", ".venv/")):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                bases = {ast.unparse(base).split(".")[-1] for base in node.bases}
                assert "Connector" not in bases, f"{name} has a connector"
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module or ""]
            if any(module.split(".")[0] == "connectors" for module in modules):
                importing.add(name)
    assert importing == set()


# ---- the schema ---------------------------------------------------------------------------------

ITEM, SALE, COUNT, PURCHASE = ITEMS[0], SALES[1], STOCK[0], PURCHASES[0]


@pytest.mark.parametrize(
    ("record", "changes"),
    [
        (ITEM, {"sku": ""}),
        (ITEM, {"sku": " RICE"}),
        (ITEM, {"sku": "R\u200bICE"}),
        (ITEM, {"sku": "x" * 101}),
        (ITEM, {"sku": 12}),
        (ITEM, {"external_id": ""}),
        (ITEM, {"stock_unit": "KGM"}),  # the code of the ERP, not translated
        (ITEM, {"is_active": "X"}),
        (ITEM, {"category": ""}),
        (ITEM, {"net_content_unit": None}),
        (ITEM, {"net_content_unit": "box"}),
        (ITEM, {"net_content_quantity": Decimal(0)}),
        (COUNT, {"on_hand": Decimal("-1")}),
        (COUNT, {"on_hand": Decimal("NaN")}),
        (COUNT, {"as_of_date": datetime(2026, 11, 1, tzinfo=UTC)}),
        (COUNT, {"as_of_date": "2026-11-01"}),
        (COUNT, {"location_code": ""}),
        (SALE, {"quantity": Decimal(0)}),
        (SALE, {"quantity": Decimal("1.0005")}),
        (SALE, {"quantity": 1.5}),
        (SALE, {"quantity": 2}),
        (SALE, {"quantity": QUANTITY_MAX + 1}),
        (SALE, {"unit_price": Decimal("1.00005")}),
        (SALE, {"unit_price": Decimal("-1")}),
        (PURCHASE, {"received_date": PURCHASE.ordered_date - timedelta(days=1)}),
        (PURCHASE, {"unit_cost": None}),
        (PURCHASE, {"supplier_name": ""}),
        (a_draft(), {"lines": ()}),
        (a_draft(), {"lines": a_draft().lines[:1] * 2}),
        (a_draft(), {"currency": ""}),
        (a_draft(), {"currency": "RD$"}),
        (a_draft(), {"idempotency_key": "7"}),
    ],
)
def test_a_value_that_does_not_fit_is_refused(record: Any, changes: dict[str, Any]) -> None:
    with pytest.raises(InvalidRecord):
        replace(record, **changes)


def test_the_largest_values_and_trailing_zeros_fit() -> None:
    replace(SALE, quantity=QUANTITY_MAX, unit_price=Decimal("9999999999.9999"))
    assert replace(SALE, quantity=Decimal("2.5000")) == replace(SALE, quantity=Decimal("2.5"))


@pytest.mark.parametrize(
    ("record", "field", "model", "column"),
    [
        (ITEM, "sku", Item, "sku"),
        (ITEM, "name", Item, "name"),
        (ITEM, "category", Category, "name"),
        (COUNT, "location_code", Location, "code"),
        (PURCHASE, "supplier_name", Supplier, "name"),
        (a_draft(), "content_hash", Approval, "content_hash"),
    ],
)
def test_the_longest_text_is_that_of_the_column(
    record: Any, field: str, model: Any, column: str
) -> None:
    length = model._meta.get_field(column).max_length
    replace(record, **{field: "x" * length})
    with pytest.raises(InvalidRecord):
        replace(record, **{field: "x" * (length + 1)})


# ---- an approved order as a draft ---------------------------------------------------------------


@pytest.fixture
def order(world: World, tenant: Tenant) -> Proposal:
    """24 of A from Main, approved."""
    Tenant.objects.filter(pk=tenant.pk).update(currency_code="DOP")
    with tenant_context(tenant):
        return a_proposal(world, State.APPROVED)


def test_an_approved_order_becomes_the_same_draft_every_time(
    order: Proposal, tenant: Tenant
) -> None:
    with tenant_context(tenant):
        events = AuditEvent.objects.count()
        draft = draft_requisition(order.pk)
        line = order.lines.get()
        # Later changes in the catalog are not part of the order.
        Item.objects.filter(pk=line.item_id).update(sku="NEW", name="new")
        Supplier.objects.filter(pk=order.supplier_id).update(name="New")
        assert draft_requisition(order.pk) == draft
        assert draft.content_hash == content_hash(order.pk)
        order.refresh_from_db()
        assert (order.state, AuditEvent.objects.count()) == (State.APPROVED, events)
    assert (draft.proposal_number, draft.supplier_name, draft.currency) == (order.pk, "Main", "DOP")
    (sent,) = draft.lines
    assert (sent.sku, sent.item_name, sent.stock_unit) == ("A", "name A", "bag")
    assert (sent.quantity, sent.unit_cost) == (Decimal(24), line.unit_cost)
    erp = InMemoryErp()
    assert erp.connector().create_draft_requisition(draft).already_existed is False


@pytest.mark.parametrize("state", [state for state in State if state != State.APPROVED])
def test_an_order_in_another_state_has_no_draft(world: World, tenant: Tenant, state: State) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world, state)
        with pytest.raises(NotSendable):
            draft_requisition(proposal.pk)


def test_an_order_with_an_inactive_supplier_has_no_draft(order: Proposal, tenant: Tenant) -> None:
    with tenant_context(tenant):
        Supplier.objects.filter(pk=order.supplier_id).update(is_active=False)
        with pytest.raises(NotSendable):
            draft_requisition(order.pk)


def test_an_order_that_is_not_what_was_approved_has_no_draft(
    order: Proposal, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("connectors.requisitions.content_hash", lambda pk: "1:other")
    with tenant_context(tenant), pytest.raises(ApprovalMismatch):
        draft_requisition(order.pk)


def test_an_order_without_a_currency_has_no_draft(world: World, tenant: Tenant) -> None:
    Tenant.objects.filter(pk=tenant.pk).update(currency_code=None)
    with tenant_context(Tenant.objects.get(pk=tenant.pk)):
        proposal = a_proposal(world, State.APPROVED)
        with pytest.raises(InvalidRecord):
            draft_requisition(proposal.pk)


def test_another_tenant_gets_no_draft(world: World, order: Proposal) -> None:
    with tenant_context(world.b.tenant), pytest.raises(Proposal.DoesNotExist):
        draft_requisition(order.pk)


def test_the_key_never_changes_and_belongs_to_one_proposal() -> None:
    def key(**changes: Any) -> UUID:
        created = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        return idempotency_key(
            Proposal(**{"tenant_id": 1, "pk": 7, "created_at": created, **changes})
        )

    # Pinned: another value would send again what was already sent.
    assert key() == UUID("b79bdcd9-f569-5fba-964b-c9a3fda8d7aa")
    elsewhere = datetime(2026, 12, 1, 8, 0, tzinfo=timezone(timedelta(hours=-4)))
    assert key(created_at=elsewhere) == key()
    assert key(revision=5, state="approved", supplier_name="other") == key()
    others = [
        key(tenant_id=2),
        key(pk=8),
        key(created_at=datetime(2026, 12, 1, 12, 0, 0, 1, tzinfo=UTC)),
    ]
    assert len({key(), *others}) == 4
