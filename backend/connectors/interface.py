"""What a connector to an ERP does, and how it fails. tests/connector_contract.py tests it."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import date

from .schema import (
    DraftRequisition,
    ItemRecord,
    PurchaseRecord,
    RequisitionReceipt,
    SaleRecord,
    StockRecord,
)


class ConnectorError(Exception):
    """The ERP did not do what was asked. The message is for the log, without credentials."""


class ConnectorUnavailable(ConnectorError):
    """No answer, or not a usable one. A write may have happened all the same, so the only right
    next step is the same call again, with the same idempotency key."""


class ConnectorRejected(ConnectorError):
    """The ERP refused, and nothing was written. The same call would be refused again."""


class IdempotencyConflict(ConnectorError):
    """The key already has a requisition with other contents. Nothing was written, and a person has
    to look: the order changed after it was sent."""


class Connector(ABC):
    """One client's ERP. An instance belongs to one tenant and holds that tenant's connection, so
    no method takes a tenant.

    READING. Each method gives every record or raises: an iterator that fails half way raises, it
    never just ends. So whoever reads keeps nothing until the iterator is finished. A row that does
    not fit the schema raises InvalidRecord. None is left out in silence.

    WRITING. `create_draft_requisition` is the only write, and it makes a draft. By design there is
    no method to submit, approve, release or order: a person does that in the ERP. A connector adds
    no public method of its own.
    """

    @abstractmethod
    def read_items(self) -> Iterator[ItemRecord]:
        """Every item, the inactive ones included. A SKU appears once."""

    @abstractmethod
    def read_stock(self) -> Iterator[StockRecord]:
        """The latest stock of every item at every location that the ERP has a figure for. Zero is a
        figure. An item without one is missing here, never zero."""

    @abstractmethod
    def read_sales(self, start: date, end: date) -> Iterator[SaleRecord]:
        """The sales from `start` to `end`, both included. Raises ValueError if they are swapped."""

    @abstractmethod
    def read_purchases(self, start: date, end: date) -> Iterator[PurchaseRecord]:
        """The purchases ordered from `start` to `end`, both included, whether received or not.
        Raises ValueError if they are swapped."""

    @abstractmethod
    def create_draft_requisition(self, draft: DraftRequisition) -> RequisitionReceipt:
        """Make the draft in the ERP, at most once for each idempotency key.

        The key is stored with the requisition in the ERP. When it is already there with an equal
        draft, the answer is that requisition, also if the first answer was lost or two calls run at
        the same time. With another draft it raises IdempotencyConflict and changes nothing.
        """
