"""The canonical records: what every connector reads and writes, whatever the ERP calls it.

A record is checked when it is made, with the limits of the columns that will store it, so a value
that does not fit raises InvalidRecord in the connector and is never rounded, cut or guessed. The
connector translates codes (units, for example) and removes the padding of its ERP.

Quantities are in the stock unit of the item, and costs are per stock unit in the one currency of
the client. Nothing here converts.

Records refer to an item by SKU, to a location by code and to a supplier by name, as the CSV import
does. `external_id` is the id of the row in the ERP: unique in its kind and the same in every read,
so that a row read twice can be recognised.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from catalog.quantities import QUANTITY_DECIMAL_PLACES, QUANTITY_MAX
from catalog.units import ALL_CODES, NET_CONTENT_CODES

COST_DECIMAL_PLACES = 4
COST_MAX = Decimal("9999999999.9999")
NET_CONTENT_MAX = Decimal("999999999.999")


class InvalidRecord(ValueError):
    """A value that the canonical schema does not accept. The message is for the log."""


def _text(name: str, value: object, max_length: int) -> None:
    if not isinstance(value, str) or not value or value != value.strip():
        raise InvalidRecord(f"{name} must be a text without spaces around it, not {value!r}")
    if len(value) > max_length:
        raise InvalidRecord(f"{name} is longer than {max_length} characters")
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in value):
        raise InvalidRecord(f"{name} has control or invisible characters: {value!r}")


def _number(
    name: str, value: object, *, maximum: Decimal, places: int, above_zero: bool = False
) -> None:
    # A float or an int is refused too: a number that went through a float may have changed.
    if not isinstance(value, Decimal) or not value.is_finite():
        raise InvalidRecord(f"{name} must be a finite Decimal, not {value!r}")
    if value < 0 or value > maximum or (above_zero and value == 0):
        raise InvalidRecord(f"{name} is out of range: {value}")
    if value != round(value, places):
        raise InvalidRecord(f"{name} has more than {places} decimals: {value}")


def _quantity(name: str, value: object, *, above_zero: bool = True) -> None:
    _number(
        name, value, maximum=QUANTITY_MAX, places=QUANTITY_DECIMAL_PLACES, above_zero=above_zero
    )


def _cost(name: str, value: object) -> None:
    _number(name, value, maximum=COST_MAX, places=COST_DECIMAL_PLACES)


def _date(name: str, value: object) -> None:
    # A datetime is a date for Python, but its day depends on a time zone.
    if not isinstance(value, date) or isinstance(value, datetime):
        raise InvalidRecord(f"{name} must be a date without a time, not {value!r}")


def _unit(name: str, value: object, codes: tuple[str, ...]) -> None:
    if value not in codes:
        raise InvalidRecord(f"{name} is not a known unit: {value!r}")


@dataclass(frozen=True, kw_only=True)
class ItemRecord:
    external_id: str
    sku: str
    name: str
    stock_unit: str  # a code of catalog/units.py
    is_active: bool
    category: str | None = None
    # What one stock unit contains, such as 5 lb. Both or neither.
    net_content_quantity: Decimal | None = None
    net_content_unit: str | None = None

    def __post_init__(self) -> None:
        _text("external_id", self.external_id, 200)
        _text("sku", self.sku, 100)
        _text("name", self.name, 200)
        _unit("stock_unit", self.stock_unit, ALL_CODES)
        if not isinstance(self.is_active, bool):
            raise InvalidRecord(f"is_active must be true or false, not {self.is_active!r}")
        if self.category is not None:
            _text("category", self.category, 200)
        if (self.net_content_quantity is None) != (self.net_content_unit is None):
            raise InvalidRecord("net content needs both a quantity and a unit, or neither")
        if self.net_content_quantity is not None:
            _number(
                "net_content_quantity",
                self.net_content_quantity,
                maximum=NET_CONTENT_MAX,
                places=3,
                above_zero=True,
            )
            _unit("net_content_unit", self.net_content_unit, NET_CONTENT_CODES)


@dataclass(frozen=True, kw_only=True)
class StockRecord:
    """What is on hand of an item at a location at the end of a day. An ERP that allows negative
    stock has no canonical record for it: the connector must raise."""

    sku: str
    location_code: str
    as_of_date: date
    on_hand: Decimal

    def __post_init__(self) -> None:
        _text("sku", self.sku, 100)
        _text("location_code", self.location_code, 50)
        _date("as_of_date", self.as_of_date)
        _quantity("on_hand", self.on_hand, above_zero=False)


@dataclass(frozen=True, kw_only=True)
class SaleRecord:
    external_id: str
    date: date
    sku: str
    location_code: str
    quantity: Decimal
    unit_price: Decimal | None = None  # None: the ERP does not say

    def __post_init__(self) -> None:
        _text("external_id", self.external_id, 200)
        _date("date", self.date)
        _text("sku", self.sku, 100)
        _text("location_code", self.location_code, 50)
        _quantity("quantity", self.quantity)
        if self.unit_price is not None:
            _cost("unit_price", self.unit_price)


@dataclass(frozen=True, kw_only=True)
class PurchaseRecord:
    external_id: str
    supplier_name: str
    sku: str
    location_code: str
    ordered_date: date
    received_date: date | None  # None: still on its way
    quantity: Decimal
    unit_cost: Decimal

    def __post_init__(self) -> None:
        _text("external_id", self.external_id, 200)
        _text("supplier_name", self.supplier_name, 200)
        _text("sku", self.sku, 100)
        _text("location_code", self.location_code, 50)
        _date("ordered_date", self.ordered_date)
        if self.received_date is not None:
            _date("received_date", self.received_date)
            if self.received_date < self.ordered_date:
                raise InvalidRecord("received_date is before ordered_date")
        _quantity("quantity", self.quantity)
        _cost("unit_cost", self.unit_cost)


@dataclass(frozen=True, kw_only=True)
class RequisitionLine:
    sku: str
    item_name: str
    stock_unit: str
    quantity: Decimal
    unit_cost: Decimal

    def __post_init__(self) -> None:
        _text("sku", self.sku, 100)
        _text("item_name", self.item_name, 200)
        _unit("stock_unit", self.stock_unit, ALL_CODES)
        _quantity("quantity", self.quantity)
        _cost("unit_cost", self.unit_cost)


@dataclass(frozen=True, kw_only=True)
class DraftRequisition:
    """An approved order, for the ERP to keep as a draft that a person there releases.

    It has only what was approved, and nothing that depends on the moment of sending, so a second
    attempt makes an equal one. It does not say where the goods go: an order does not say it either.
    """

    idempotency_key: UUID  # one for each proposal, see requisitions.idempotency_key
    proposal_number: int
    content_hash: str  # of the approval, so that the requisition can be traced to it
    supplier_name: str
    currency: str  # ISO 4217
    lines: tuple[RequisitionLine, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.idempotency_key, UUID):
            raise InvalidRecord("idempotency_key must be a UUID")
        _text("content_hash", self.content_hash, 80)
        _text("supplier_name", self.supplier_name, 200)
        # Without one the ERP would assume its own.
        if not re.fullmatch("[A-Z]{3}", self.currency):
            raise InvalidRecord(f"currency must be an ISO 4217 code, not {self.currency!r}")
        if not isinstance(self.lines, tuple) or not self.lines:
            raise InvalidRecord("a requisition needs a tuple with at least one line")
        if len({line.sku for line in self.lines}) != len(self.lines):
            raise InvalidRecord("a requisition has one line for each item")


@dataclass(frozen=True, kw_only=True)
class RequisitionReceipt:
    """What the ERP answered: the draft that exists there for this key."""

    idempotency_key: UUID
    external_id: str  # its number in the ERP
    already_existed: bool  # an earlier attempt had made it

    def __post_init__(self) -> None:
        _text("external_id", self.external_id, 200)
