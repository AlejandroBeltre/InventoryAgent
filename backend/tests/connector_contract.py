"""The contract of every ERP connector (FR-H1). A connector is tested by a subclass of
`ConnectorContract`, named Test..., with a fixture `erp` that gives an empty `Erp` of its own.
tests/test_connectors.py does it for the in-memory one.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from connectors.interface import Connector, ConnectorUnavailable, IdempotencyConflict
from connectors.schema import (
    DraftRequisition,
    ItemRecord,
    PurchaseRecord,
    RequisitionLine,
    SaleRecord,
    StockRecord,
)

DAYS = [date(2026, 11, day) for day in (1, 2, 3, 4)]
ITEMS = [
    ItemRecord(
        external_id="1",
        sku="RICE",
        name="Arroz añejo",
        stock_unit="bag",
        is_active=True,
        category="Granos",
        net_content_quantity=Decimal("5"),
        net_content_unit="lb",
    ),
    ItemRecord(external_id="2", sku="OLD", name="Old item", stock_unit="kg", is_active=False),
]
STOCK = [
    StockRecord(sku="RICE", location_code="MAIN", as_of_date=DAYS[3], on_hand=Decimal("2.125")),
    StockRecord(sku="OLD", location_code="MAIN", as_of_date=DAYS[3], on_hand=Decimal("0")),
]
# Two equal sales on one day are two sales.
SALES = [
    SaleRecord(
        external_id=f"s{number}",
        date=day,
        sku="RICE",
        location_code="MAIN",
        quantity=Decimal("1.5"),
        unit_price=price,
    )
    for number, (day, price) in enumerate(
        [(DAYS[0], None), (DAYS[1], Decimal("9.9999")), (DAYS[1], Decimal("9.9999"))]
        + [(DAYS[2], Decimal("0")), (DAYS[3], None)]
    )
]
PURCHASES = [
    PurchaseRecord(
        external_id=f"p{number}",
        supplier_name="Main",
        sku="RICE",
        location_code="MAIN",
        ordered_date=day,
        received_date=received,
        quantity=Decimal("10"),
        unit_cost=Decimal("3.25"),
    )
    for number, (day, received) in enumerate(
        [(DAYS[0], DAYS[2]), (DAYS[1], None), (DAYS[2], DAYS[3]), (DAYS[3], None)]
    )
]


def a_draft() -> DraftRequisition:
    return DraftRequisition(
        idempotency_key=uuid4(),
        proposal_number=7,
        content_hash="1:abc",
        supplier_name="Main",
        currency="DOP",
        lines=(
            RequisitionLine(
                sku="RICE",
                item_name="Arroz añejo",
                stock_unit="bag",
                quantity=Decimal("24.000"),
                unit_cost=Decimal("3.2500"),
            ),
            RequisitionLine(
                sku="OLD",
                item_name="Old item",
                stock_unit="kg",
                quantity=Decimal("0.125"),
                unit_cost=Decimal("0"),
            ),
        ),
    )


@dataclass(frozen=True)
class Stored:
    """A requisition as it is in the ERP, read there and not through the connector."""

    external_id: str
    draft: DraftRequisition
    is_draft: bool  # nobody released it


@dataclass
class Contents:
    items: list[ItemRecord] = field(default_factory=list)
    stock: list[StockRecord] = field(default_factory=list)
    sales: list[SaleRecord] = field(default_factory=list)
    purchases: list[PurchaseRecord] = field(default_factory=list)


class Erp(ABC):
    """The system behind the connector, as the tests handle it: a fake, a mock server or a test
    system."""

    @abstractmethod
    def connector(self) -> Connector:
        """A new connector to this ERP, as after a restart."""

    @abstractmethod
    def fill(self, contents: Contents) -> None: ...

    @abstractmethod
    def requisitions(self) -> list[Stored]: ...

    @abstractmethod
    def break_reads(self) -> None:
        """From now on every read stops after its first record."""

    @abstractmethod
    def refuse_next_call(self) -> None:
        """The next call does not reach the ERP."""

    @abstractmethod
    def lose_next_answer(self) -> None:
        """The next call does its work in the ERP, and its answer is lost."""


class ConnectorContract:
    @pytest.fixture
    def filled(self, erp: Erp) -> Erp:
        erp.fill(Contents(ITEMS, STOCK, SALES, PURCHASES))
        return erp

    # ---- reading

    def test_an_empty_erp_gives_no_records(self, erp: Erp) -> None:
        connector = erp.connector()
        assert list(connector.read_items()) == []
        assert list(connector.read_stock()) == []
        assert list(connector.read_sales(DAYS[0], DAYS[3])) == []
        assert list(connector.read_purchases(DAYS[0], DAYS[3])) == []

    def test_every_record_is_read_exactly_and_the_same_twice(self, filled: Erp) -> None:
        for connector in (filled.connector(), filled.connector()):
            items = sorted(connector.read_items(), key=lambda row: row.external_id)
            assert items == ITEMS
            stock = sorted(connector.read_stock(), key=lambda row: row.sku, reverse=True)
            assert stock == STOCK
            sales = connector.read_sales(DAYS[0], DAYS[3])
            assert sorted(sales, key=lambda row: row.external_id) == SALES
            purchases = connector.read_purchases(DAYS[0], DAYS[3])
            assert sorted(purchases, key=lambda row: row.external_id) == PURCHASES

    def test_a_period_includes_both_its_days_and_nothing_else(self, filled: Erp) -> None:
        connector = filled.connector()
        sales = connector.read_sales(DAYS[1], DAYS[2])
        assert sorted(row.external_id for row in sales) == ["s1", "s2", "s3"]
        purchases = connector.read_purchases(DAYS[1], DAYS[2])
        assert sorted(row.external_id for row in purchases) == ["p1", "p2"]
        assert [row.external_id for row in connector.read_sales(DAYS[0], DAYS[0])] == ["s0"]

    def test_a_swapped_period_is_an_error_and_not_an_empty_answer(self, filled: Erp) -> None:
        connector = filled.connector()
        with pytest.raises(ValueError):
            list(connector.read_sales(DAYS[1], DAYS[0]))
        with pytest.raises(ValueError):
            list(connector.read_purchases(DAYS[1], DAYS[0]))

    def test_a_read_that_stops_half_way_raises(self, filled: Erp) -> None:
        filled.break_reads()
        connector = filled.connector()
        for read in (
            connector.read_items,
            connector.read_stock,
            lambda: connector.read_sales(DAYS[0], DAYS[3]),
            lambda: connector.read_purchases(DAYS[0], DAYS[3]),
        ):
            with pytest.raises(ConnectorUnavailable):
                list(read())

    # ---- the draft requisition

    def test_a_requisition_is_stored_as_it_was_given_and_as_a_draft(self, filled: Erp) -> None:
        draft = a_draft()
        receipt = filled.connector().create_draft_requisition(draft)
        assert receipt.idempotency_key == draft.idempotency_key
        assert receipt.already_existed is False
        assert filled.requisitions() == [Stored(receipt.external_id, draft, is_draft=True)]

    def test_the_same_key_makes_one_requisition(self, filled: Erp) -> None:
        draft = a_draft()
        first = filled.connector().create_draft_requisition(draft)
        # Another connector: the key is kept in the ERP and not in the process.
        again = filled.connector().create_draft_requisition(replace(draft))
        assert again == replace(first, already_existed=True)
        assert filled.requisitions() == [Stored(first.external_id, draft, is_draft=True)]

    def test_another_key_makes_another_requisition(self, filled: Erp) -> None:
        # The contents may be equal: two proposals can order the same.
        draft = a_draft()
        other = replace(draft, idempotency_key=uuid4())
        connector = filled.connector()
        receipts = [connector.create_draft_requisition(each) for each in (draft, other)]
        assert receipts[0].external_id != receipts[1].external_id
        assert [receipt.already_existed for receipt in receipts] == [False, False]
        assert len(filled.requisitions()) == 2

    @pytest.mark.parametrize("change", ["quantity", "supplier", "hash", "fewer_lines"])
    def test_the_same_key_with_other_contents_is_a_conflict(self, filled: Erp, change: str) -> None:
        draft = a_draft()
        first, second = draft.lines
        other = {
            "quantity": replace(draft, lines=(replace(first, quantity=Decimal("25")), second)),
            "supplier": replace(draft, supplier_name="Other"),
            "hash": replace(draft, content_hash="1:def"),
            "fewer_lines": replace(draft, lines=(first,)),
        }[change]
        connector = filled.connector()
        connector.create_draft_requisition(draft)
        before = filled.requisitions()
        with pytest.raises(IdempotencyConflict):
            connector.create_draft_requisition(other)
        assert filled.requisitions() == before

    def test_a_lost_answer_is_repaired_by_the_same_call(self, filled: Erp) -> None:
        draft = a_draft()
        filled.lose_next_answer()
        with pytest.raises(ConnectorUnavailable):
            filled.connector().create_draft_requisition(draft)
        receipt = filled.connector().create_draft_requisition(draft)
        assert receipt.already_existed is True
        assert filled.requisitions() == [Stored(receipt.external_id, draft, is_draft=True)]

    def test_a_call_that_never_arrived_can_be_repeated(self, filled: Erp) -> None:
        draft = a_draft()
        filled.refuse_next_call()
        with pytest.raises(ConnectorUnavailable):
            filled.connector().create_draft_requisition(draft)
        assert filled.requisitions() == []
        assert filled.connector().create_draft_requisition(draft).already_existed is False
        assert len(filled.requisitions()) == 1

    def test_calls_at_the_same_time_make_one_requisition(self, filled: Erp) -> None:
        draft = a_draft()
        connectors = [filled.connector() for _ in range(8)]
        with ThreadPoolExecutor(len(connectors)) as pool:
            receipts = list(pool.map(lambda c: c.create_draft_requisition(draft), connectors))
        assert len({receipt.external_id for receipt in receipts}) == 1
        assert [receipt.already_existed for receipt in receipts].count(False) == 1
        assert len(filled.requisitions()) == 1

    # ---- what it must not have

    def test_it_can_do_nothing_else(self, erp: Erp) -> None:
        """No way to submit, release or order (see Connector)."""
        connector = erp.connector()
        assert isinstance(connector, Connector)
        assert public_names(type(connector)) == public_names(Connector)


def public_names(kind: type) -> set[str]:
    return {name for name in dir(kind) if not name.startswith("_")}


__all__ = ["ConnectorContract", "Contents", "Erp", "Stored", "a_draft", "public_names"]
