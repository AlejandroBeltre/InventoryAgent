"""What each template holds: its columns, how each cell is read, and by which rule.

The rule of a column is the API's own serializer field, so a value is accepted here exactly when
the API accepts it. This module only turns a cell into what that field expects, and the field's
error code into the import's row code.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import cache, cached_property
from typing import Any, Literal

from catalog.serializers import ItemSerializer, SupplierPartSerializer, SupplierSerializer
from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext as _
from history.serializers import PurchaseSerializer, SaleSerializer, StockRecordSerializer
from history.validation import MIN_HISTORY_DATE, max_history_date
from rest_framework import serializers

from .models import Entity
from .readers import Cell

Kind = Literal["text", "choice", "boolean", "decimal", "integer", "date"]
TRUE_WORDS = frozenset({"true", "yes", "sí", "si", "verdadero"})
FALSE_WORDS = frozenset({"false", "no", "falso"})
_INTEGER = r"-?[0-9]{1,40}"


class CellProblem(Exception):
    """One cell is refused. `code` is a key of messages.ROW_MESSAGES."""

    def __init__(self, code: str, **params: Any) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class Column:
    key: str
    kind: Kind
    label: Callable[[], str]  # in the active language
    hint: Callable[[], str]
    serializer: type[serializers.Serializer[Any]]
    field_name: str
    required: bool = True

    @cached_property
    def field(self) -> Any:
        return self.serializer().fields[self.field_name]

    @property
    def allowed(self) -> list[str]:
        """The accepted codes of a unit or choice column."""
        field = self.field
        codes = getattr(field, "codes", None)
        return list(codes if codes is not None else field.choices)

    def parse(self, cell: Cell | None) -> Any:
        """The value to store, None for a blank optional cell, or CellProblem."""
        if cell is None:
            if self.required:
                raise CellProblem("required")
            return None
        if cell.problem:
            raise CellProblem(cell.problem)
        try:
            return self.field.run_validation(_READ[self.kind](cell))
        except serializers.ValidationError as exc:
            code = exc.get_codes()[0]  # type: ignore[index]
            raise self._problem(str(code)) from None

    def _problem(self, code: str) -> CellProblem:
        field = self.field
        if self.kind == "text":
            if code == "max_length":
                return CellProblem("too_long", max=field.max_length)
            return CellProblem(_TEXT_CODES[code])
        if self.kind == "choice":
            name = "invalid_unit" if hasattr(field, "codes") else "invalid_choice"
            return CellProblem(name, allowed=self.allowed)
        if self.kind == "date":
            if code == "out_of_range":
                return CellProblem(
                    "date_out_of_range",
                    min=MIN_HISTORY_DATE.isoformat(),
                    max=max_history_date(field.days_ahead).isoformat(),
                )
            return CellProblem("invalid_date")
        if code == "min_value":
            return CellProblem("positive_number" if field.min_value > 0 else "negative")
        if self.kind == "integer":
            if code == "max_value":
                return CellProblem("max_quantity", max=field.max_value)
            return CellProblem("not_integer")
        if code == "max_decimal_places":
            return CellProblem("max_decimals", max=field.decimal_places)
        if code in ("max_whole_digits", "max_digits"):
            step = Decimal(1).scaleb(-field.decimal_places)
            largest = Decimal(10) ** (field.max_digits - field.decimal_places) - step
            return CellProblem("max_quantity", max=str(largest))
        return CellProblem("decimal_format")


_TEXT_CODES = {
    "blank": "required",
    "whitespace": "whitespace",
    "control_characters": "control_characters",
    "null_characters_not_allowed": "control_characters",
    "surrogate_characters_not_allowed": "control_characters",
    "invisible_characters": "invisible_characters",
}


# ---- a cell, as the API field expects it --------------------------------------------------------


def _read_text(cell: Cell) -> str:
    if isinstance(cell.value, str) or cell.plain:
        return cell.text
    raise CellProblem("not_text")  # what Excel shows may differ from what it holds


def _read_choice(cell: Cell) -> str:
    return cell.text


def _read_boolean(cell: Cell) -> bool:
    if isinstance(cell.value, bool):
        return cell.value
    word = cell.value.casefold() if isinstance(cell.value, str) else ""
    if word in TRUE_WORDS or word in FALSE_WORDS:
        return word in TRUE_WORDS
    raise CellProblem("invalid_boolean")


def _read_decimal(cell: Cell) -> str:
    if isinstance(cell.value, str | Decimal) and not isinstance(cell.value, bool):
        return cell.text
    raise CellProblem("decimal_format")


def _read_integer(cell: Cell) -> int:
    if isinstance(cell.value, str) and re.fullmatch(_INTEGER, cell.value):
        return int(cell.value)
    number = cell.value
    if isinstance(number, Decimal) and number.is_finite():
        whole = number.to_integral_value()  # exact for any size, unlike % 1
        if number == whole:
            return int(whole)
    raise CellProblem("not_integer")


def _read_date(cell: Cell) -> str:
    # A date cell with a time of day has a longer text, which the field refuses.
    if isinstance(cell.value, str | datetime):
        return cell.text
    raise CellProblem("invalid_date")


_READ: dict[Kind, Callable[[Cell], Any]] = {
    "text": _read_text,
    "choice": _read_choice,
    "boolean": _read_boolean,
    "decimal": _read_decimal,
    "integer": _read_integer,
    "date": _read_date,
}


# ---- the templates ------------------------------------------------------------------------------


def _quantity_hint() -> str:
    return _("Digits and one decimal point, up to 3 decimals, for example 12.5.")


def _money_hint() -> str:
    return _("Digits and one decimal point, up to 4 decimals, for example 3.25.")


def _date_hint() -> str:
    return _("A date as YYYY-MM-DD.")


def _boolean_hint() -> str:
    return _("Yes or no.")


def _active_hint() -> str:
    return _("Yes or no. Blank means yes.")


_SKU = Column(
    "sku",
    "text",
    lambda: _("SKU"),
    lambda: _("The item's SKU, exactly as it is stored."),
    ItemSerializer,
    "sku",
)
_SUPPLIER = Column(
    "supplier",
    "text",
    lambda: _("Supplier"),
    lambda: _("The supplier's name, exactly as it is stored."),
    SupplierSerializer,
    "name",
)

COLUMNS: dict[Entity, tuple[Column, ...]] = {
    Entity.ITEMS: (
        Column(
            "sku",
            "text",
            lambda: _("SKU"),
            lambda: _("The item's own code. It must not exist yet."),
            ItemSerializer,
            "sku",
        ),
        Column(
            "name", "text", lambda: _("Name"), lambda: _("The item's name."), ItemSerializer, "name"
        ),
        Column(
            "stock_unit",
            "choice",
            lambda: _("Stock unit"),
            lambda: _("The code of the unit in which you count and order the item."),
            ItemSerializer,
            "stock_unit",
        ),
        Column(
            "net_content_quantity",
            "decimal",
            lambda: _("Net content quantity"),
            lambda: _("What one stock unit holds, for example 5. Needs a net content unit too."),
            ItemSerializer,
            "net_content_quantity",
            required=False,
        ),
        Column(
            "net_content_unit",
            "choice",
            lambda: _("Net content unit"),
            lambda: _("The code of a weight or volume unit."),
            ItemSerializer,
            "net_content_unit",
            required=False,
        ),
        Column(
            "is_active",
            "boolean",
            lambda: _("Active"),
            _active_hint,
            ItemSerializer,
            "is_active",
            required=False,
        ),
    ),
    Entity.SUPPLIERS: (
        Column(
            "name",
            "text",
            lambda: _("Name"),
            lambda: _("The supplier's name. It must not exist yet."),
            SupplierSerializer,
            "name",
        ),
        Column(
            "is_active",
            "boolean",
            lambda: _("Active"),
            _active_hint,
            SupplierSerializer,
            "is_active",
            required=False,
        ),
    ),
    Entity.SUPPLIER_PARTS: (
        _SUPPLIER,
        _SKU,
        Column(
            "moq",
            "decimal",
            lambda: _("Minimum order"),
            lambda: _("In stock units. Up to 3 decimals. Write 1 if there is no minimum."),
            SupplierPartSerializer,
            "moq",
        ),
        Column(
            "pack_size",
            "decimal",
            lambda: _("Units per pack"),
            lambda: _("How many stock units come in one pack. Up to 3 decimals."),
            SupplierPartSerializer,
            "pack_size",
        ),
        Column(
            "pack_unit",
            "choice",
            lambda: _("Pack unit"),
            lambda: _("The code of the packaging unit the supplier ships in."),
            SupplierPartSerializer,
            "pack_unit",
        ),
        Column(
            "lead_time_days",
            "integer",
            lambda: _("Lead time (days)"),
            lambda: _("Whole days from order to delivery."),
            SupplierPartSerializer,
            "lead_time_days",
        ),
        Column(
            "unit_cost",
            "decimal",
            lambda: _("Unit cost"),
            _money_hint,
            SupplierPartSerializer,
            "unit_cost",
        ),
        Column(
            "is_active",
            "boolean",
            lambda: _("Active"),
            _active_hint,
            SupplierPartSerializer,
            "is_active",
            required=False,
        ),
    ),
    Entity.SALES: (
        Column("date", "date", lambda: _("Date"), _date_hint, SaleSerializer, "date"),
        _SKU,
        Column(
            "quantity",
            "decimal",
            lambda: _("Quantity"),
            _quantity_hint,
            SaleSerializer,
            "quantity",
        ),
        Column(
            "unit_price",
            "decimal",
            lambda: _("Unit price"),
            _money_hint,
            SaleSerializer,
            "unit_price",
            required=False,
        ),
    ),
    Entity.PURCHASES: (
        Column(
            "ordered_date",
            "date",
            lambda: _("Ordered date"),
            _date_hint,
            PurchaseSerializer,
            "ordered_date",
        ),
        Column(
            "received_date",
            "date",
            lambda: _("Received date"),
            lambda: _("A date as YYYY-MM-DD. Blank means not received yet."),
            PurchaseSerializer,
            "received_date",
            required=False,
        ),
        _SUPPLIER,
        _SKU,
        Column(
            "quantity",
            "decimal",
            lambda: _("Quantity"),
            _quantity_hint,
            PurchaseSerializer,
            "quantity",
        ),
        Column(
            "unit_cost",
            "decimal",
            lambda: _("Unit cost"),
            _money_hint,
            PurchaseSerializer,
            "unit_cost",
        ),
    ),
    Entity.STOCK: (
        Column(
            "as_of_date",
            "date",
            lambda: _("Count date"),
            _date_hint,
            StockRecordSerializer,
            "as_of_date",
        ),
        _SKU,
        Column(
            "on_hand",
            "decimal",
            lambda: _("Quantity on hand"),
            _quantity_hint,
            StockRecordSerializer,
            "on_hand",
        ),
        Column(
            "source",
            "choice",
            lambda: _("Source"),
            lambda: _("Where the number comes from. Blank means count."),
            StockRecordSerializer,
            "source",
            required=False,
        ),
        Column(
            "is_stockout",
            "boolean",
            lambda: _("Out of stock"),
            _boolean_hint,
            StockRecordSerializer,
            "is_stockout",
            required=False,
        ),
    ),
}


def normal_header(text: str) -> str:
    return " ".join(text.split()).casefold()


@cache
def header_keys(entity: Entity) -> dict[str, str]:
    """Every accepted header of `entity`: the column key and its label in each language."""
    accepted: dict[str, str] = {}
    for column in COLUMNS[entity]:
        spellings = {column.key}
        for language, _name in settings.LANGUAGES:
            with translation.override(language):
                spellings.add(column.label())
        for spelling in map(normal_header, spellings):
            if accepted.setdefault(spelling, column.key) != column.key:
                raise RuntimeError(f"{entity}: two columns share the header {spelling!r}")
    return accepted


def instruction_sheet_title() -> str:
    return _("Instructions")


@cache
def instruction_sheet_titles() -> frozenset[str]:
    """The template's second sheet in each language. It holds no data to import."""
    titles = set()
    for language, _name in settings.LANGUAGES:
        with translation.override(language):
            titles.add(instruction_sheet_title())
    return frozenset(titles)
