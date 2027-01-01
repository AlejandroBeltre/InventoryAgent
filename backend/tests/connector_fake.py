"""An ERP in memory and its connector, for the contract tests and the work of phase 2. It is with
the tests and not in the application, so that no client can ever be connected to it."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator
from datetime import date
from typing import TypeVar
from uuid import UUID

from connectors.interface import Connector, ConnectorUnavailable, IdempotencyConflict
from connectors.schema import (
    DraftRequisition,
    ItemRecord,
    PurchaseRecord,
    RequisitionReceipt,
    SaleRecord,
    StockRecord,
)

from tests.connector_contract import Contents, Erp, Stored

_R = TypeVar("_R")


class InMemoryErp(Erp):
    def __init__(self) -> None:
        self.contents = Contents()
        self.by_key: dict[UUID, Stored] = {}
        self.lock = threading.Lock()
        self.reads_break = False
        self.call_fails = False
        self.answer_lost = False

    def connector(self) -> Connector:
        return InMemoryConnector(self)

    def fill(self, contents: Contents) -> None:
        self.contents = contents

    def requisitions(self) -> list[Stored]:
        return list(self.by_key.values())

    def break_reads(self) -> None:
        self.reads_break = True

    def refuse_next_call(self) -> None:
        self.call_fails = True

    def lose_next_answer(self) -> None:
        self.answer_lost = True


class InMemoryConnector(Connector):
    def __init__(self, erp: InMemoryErp) -> None:
        self._erp = erp

    def _read(self, rows: Iterable[_R]) -> Iterator[_R]:
        for row in rows:
            yield row
            if self._erp.reads_break:
                raise ConnectorUnavailable("the connection broke")

    def read_items(self) -> Iterator[ItemRecord]:
        return self._read(self._erp.contents.items)

    def read_stock(self) -> Iterator[StockRecord]:
        return self._read(self._erp.contents.stock)

    def read_sales(self, start: date, end: date) -> Iterator[SaleRecord]:
        _check_period(start, end)
        return self._read(row for row in self._erp.contents.sales if start <= row.date <= end)

    def read_purchases(self, start: date, end: date) -> Iterator[PurchaseRecord]:
        _check_period(start, end)
        rows = self._erp.contents.purchases
        return self._read(row for row in rows if start <= row.ordered_date <= end)

    def create_draft_requisition(self, draft: DraftRequisition) -> RequisitionReceipt:
        erp = self._erp
        if erp.call_fails:
            erp.call_fails = False
            raise ConnectorUnavailable("no connection")
        with erp.lock:
            stored = erp.by_key.get(draft.idempotency_key)
            already_existed = stored is not None
            if stored is None:
                time.sleep(0.01)  # without the lock, a second call would pass the check here
                stored = Stored(f"PR-{len(erp.by_key) + 1}", draft, is_draft=True)
                erp.by_key[draft.idempotency_key] = stored
            elif stored.draft != draft:
                raise IdempotencyConflict(
                    f"{stored.external_id} has other contents for {draft.idempotency_key}"
                )
        if erp.answer_lost:
            erp.answer_lost = False
            raise ConnectorUnavailable("no answer in time")
        return RequisitionReceipt(
            idempotency_key=draft.idempotency_key,
            external_id=stored.external_id,
            already_existed=already_existed,
        )


def _check_period(start: date, end: date) -> None:
    if start > end:
        raise ValueError(f"the period starts on {start}, after its end on {end}")
