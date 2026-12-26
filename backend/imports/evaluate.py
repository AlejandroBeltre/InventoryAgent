"""Decide, for every row of a file, whether it can be imported and what it would store.

The check and the commit run this same function on the same bytes. Nothing is written here. A row
is either complete and valid or rejected with every reason found; no value is changed to fit.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from audit.services import snapshot
from catalog.models import Item, Location, Supplier, SupplierPart
from history.models import Purchase, Sale, StockRecord
from history.services import DefaultLocationMissing, get_default_location
from tenants.models import TenantOwnedModel

from .entities import COLUMNS, CellProblem, Column, header_keys, normal_header
from .models import Entity
from .readers import FileProblem, Row, Table, read_table

PROGRESS_EVERY = 1000  # rows
QUERY_CHUNK = 1000  # values in one IN (...)
MAX_LISTED = 10  # names or row numbers quoted in one message
MAX_VALUE_CHARS = 300
HISTORY_ENTITIES = (Entity.SALES, Entity.PURCHASES, Entity.STOCK)


@dataclass(frozen=True, slots=True)
class RowError:
    row: int
    column: str
    value: str
    code: str
    params: dict[str, Any]


@dataclass(slots=True)
class Candidate:
    """A row on its way through the rules. `values` holds the cells that were accepted."""

    row: Row
    values: dict[str, Any]
    ok: bool = True


@dataclass(slots=True)
class Evaluation:
    total_rows: int
    blank_rows: int
    records: list[tuple[int, TenantOwnedModel]] = field(default_factory=list)  # row number, record
    errors: list[RowError] = field(default_factory=list)
    invalid_rows: int = 0
    warnings: list[dict[str, Any]] = field(default_factory=list)
    digest: str = ""


def evaluate(
    entity: Entity,
    content: bytes,
    file_format: str,
    *,
    max_rows: int,
    on_progress: Callable[[int, int], None] = lambda done, total: None,
) -> Evaluation:
    """Raises FileProblem when the file as a whole cannot be used."""
    keys = header_keys(entity)
    table = read_table(
        content, file_format, max_rows=max_rows, known=lambda text: normal_header(text) in keys
    )
    return _Evaluator(entity, table, on_progress).run()


def _chunks(values: Iterable[Any]) -> Iterator[list[Any]]:
    ordered = sorted(values)
    for start in range(0, len(ordered), QUERY_CHUNK):
        yield ordered[start : start + QUERY_CHUNK]


def _items_by_sku(wanted: set[str]) -> dict[str, Any]:
    return {i.sku: i for chunk in _chunks(wanted) for i in Item.objects.filter(sku__in=chunk)}


def _suppliers_by_name(wanted: set[str]) -> dict[str, Any]:
    return {s.name: s for chunk in _chunks(wanted) for s in Supplier.objects.filter(name__in=chunk)}


def printable(text: str) -> str:
    """A cell value as an error report shows it: control characters escaped, long text cut."""
    shown = "".join(
        ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in text[:MAX_VALUE_CHARS]
    )
    return shown + "…" if len(text) > MAX_VALUE_CHARS else shown


class _Evaluator:
    def __init__(
        self, entity: Entity, table: Table, on_progress: Callable[[int, int], None]
    ) -> None:
        self.entity = entity
        self.table = table
        self.on_progress = on_progress
        self.errors: list[RowError] = []
        self.warnings: list[dict[str, Any]] = []
        self.columns = self._match_header()
        self.position = {column.key: index for index, column in self.columns.items()}
        self.location: Location | None = None
        if entity in HISTORY_ENTITIES:
            # FR-B5: every template says that its rows go to the default location.
            try:
                self.location = get_default_location()
            except DefaultLocationMissing:
                raise FileProblem("no_default_location") from None

    def run(self) -> Evaluation:
        total = len(self.table.rows)
        self.on_progress(0, total)
        candidates: list[Candidate] = []
        for done, row in enumerate(self.table.rows, start=1):
            candidates.append(self._parse(row))
            if done % PROGRESS_EVERY == 0:
                self.on_progress(done, total)
        records = _BUILDERS[self.entity](self, candidates)
        valid = [
            (c.row.number, record)
            for c, record in zip(candidates, records, strict=True)
            if c.ok and record is not None
        ]
        self.errors.sort(key=lambda e: (e.row, self.position.get(e.column, -1)))
        self.on_progress(total, total)
        return Evaluation(
            total_rows=total,
            blank_rows=self.table.blank_rows,
            records=valid,
            errors=self.errors,
            invalid_rows=total - len(valid),
            warnings=self.warnings,
            digest=self._digest(valid),
        )

    # ---- the header ----

    def _match_header(self) -> dict[int, Column]:
        accepted = header_keys(self.entity)
        by_key = {column.key: column for column in COLUMNS[self.entity]}
        matched: dict[int, Column] = {}
        unknown: list[str] = []
        repeated: list[str] = []
        for index, text in self.table.header.items():
            key = accepted.get(normal_header(text))
            if key is None:
                unknown.append(printable(text[:50]))
            elif by_key[key] in matched.values():
                repeated.append(key)
            else:
                matched[index] = by_key[key]
        missing = [c.key for c in by_key.values() if c.required and c not in matched.values()]
        for code, names in (
            ("missing_columns", missing),
            ("duplicate_columns", repeated),
            ("unknown_columns", unknown),
        ):
            if names:
                raise FileProblem(code, columns=names[:MAX_LISTED])
        return matched

    # ---- one row ----

    def _reject(self, candidate: Candidate, column: str, code: str, **params: Any) -> None:
        candidate.ok = False
        cell = candidate.row.cells.get(self.position.get(column, -1))
        self.errors.append(
            RowError(
                candidate.row.number, column, printable(cell.text) if cell else "", code, params
            )
        )

    def _parse(self, row: Row) -> Candidate:
        candidate = Candidate(row, {})
        last = max(self.table.header)
        # A comma inside an unquoted number ("12,5") shifts every value after it.
        if (row.width is not None and row.width <= last) or not row.cells.keys() <= (
            self.columns.keys()
        ):
            self._reject(candidate, "", "wrong_column_count")
            return candidate
        for index, column in self.columns.items():
            try:
                candidate.values[column.key] = column.parse(row.cells.get(index))
            except CellProblem as problem:
                self._reject(candidate, column.key, problem.code, **problem.params)
        return candidate

    # ---- rules over the whole file ----

    def _unique(
        self,
        candidates: list[Candidate],
        key_of: Callable[[Candidate], Any],
        column: str,
        existing: Callable[[set[Any]], set[Any]],
    ) -> None:
        """Refuse a key that exists already, and EVERY row of a key that the file repeats: taking
        one of them would be a guess."""
        rows: dict[Any, list[Candidate]] = defaultdict(list)
        for candidate in candidates:
            key = key_of(candidate)
            if key is not None:
                rows[key].append(candidate)
        taken = existing(set(rows))
        for key, same in rows.items():
            for candidate in same:
                if key in taken:
                    self._reject(candidate, column, "already_exists")
                if len(same) > 1:
                    other = same[0] if candidate is not same[0] else same[1]
                    self._reject(candidate, column, "duplicate_in_file", other=other.row.number)

    def _warn_similar(self, candidates: list[Candidate], column: str, stored: set[str]) -> None:
        """Keys that differ only in case are allowed, but are more often a mistake."""
        spellings: dict[str, set[str]] = defaultdict(set)
        for text in stored:
            spellings[text.casefold()].add(text)
        for candidate in candidates:
            if candidate.ok:
                text = candidate.values[column]
                spellings[text.casefold()].add(text)
        rows = [
            c.row.number
            for c in candidates
            if c.ok and len(spellings[c.values[column].casefold()]) > 1
        ]
        if rows:
            self.warnings.append(
                {
                    "code": "similar_key",
                    "params": {"count": len(rows), "rows": rows[:MAX_LISTED]},
                }
            )

    def _named(
        self,
        candidates: list[Candidate],
        find: Callable[[set[str]], dict[str, Any]],
        column: str,
        code: str,
    ) -> list[Any]:
        """The record each row names, or None (and a rejection when there is no such record)."""
        wanted = {c.values[column] for c in candidates if column in c.values}
        found = find(wanted)
        result = []
        for candidate in candidates:
            obj = found.get(candidate.values.get(column, ""))
            if obj is None and column in candidate.values:
                self._reject(candidate, column, code)
            result.append(obj)
        return result

    def _items(self, candidates: list[Candidate]) -> list[Item | None]:
        return self._named(candidates, _items_by_sku, "sku", "unknown_item")

    def _suppliers(self, candidates: list[Candidate]) -> list[Supplier | None]:
        return self._named(candidates, _suppliers_by_name, "supplier", "unknown_supplier")

    def _refuse_inactive(self, candidate: Candidate, column: str, code: str, obj: Any) -> None:
        if obj is not None and not obj.is_active:
            self._reject(candidate, column, code)

    # ---- one builder per entity: the record of each row, or None ----

    def _build_named(
        self,
        candidates: list[Candidate],
        model: Any,
        name: str,
        find: Callable[[set[str]], dict[str, Any]],
    ) -> list[Any]:
        """Items and suppliers: a text key, unique in the tenant."""
        self._unique(
            candidates,
            lambda c: c.values.get(name),
            name,
            lambda keys: set(find(keys)),
        )
        if any(c.ok for c in candidates):
            self._warn_similar(
                candidates, name, set(model.objects.values_list(name, flat=True).iterator())
            )
        return [model(**_given(c.values)) if c.ok else None for c in candidates]

    def _build_items(self, candidates: list[Candidate]) -> list[Any]:
        pair = ("net_content_quantity", "net_content_unit")
        for candidate in candidates:
            filled = [key for key in pair if self.position.get(key) in candidate.row.cells]
            if len(filled) == 1 and candidate.values:
                missing = pair[1 - pair.index(filled[0])]
                self._reject(candidate, missing, "net_content_both")
        return self._build_named(candidates, Item, "sku", _items_by_sku)

    def _build_suppliers(self, candidates: list[Candidate]) -> list[Any]:
        return self._build_named(candidates, Supplier, "name", _suppliers_by_name)

    def _build_supplier_parts(self, candidates: list[Candidate]) -> list[Any]:
        items, suppliers = self._items(candidates), self._suppliers(candidates)
        pairs: dict[int, tuple[int, int]] = {}
        for candidate, item, supplier in zip(candidates, items, suppliers, strict=True):
            self._refuse_inactive(candidate, "sku", "item_inactive", item)
            self._refuse_inactive(candidate, "supplier", "supplier_inactive", supplier)
            if item is not None and supplier is not None:
                pairs[candidate.row.number] = (supplier.pk, item.pk)
        self._unique(
            candidates,
            lambda c: pairs.get(c.row.number),
            "sku",
            lambda keys: set(_parts_of(keys)) & keys,
        )
        return [
            SupplierPart(supplier=supplier, item=item, **_given(c.values, "supplier", "sku"))
            if c.ok
            else None
            for c, item, supplier in zip(candidates, items, suppliers, strict=True)
        ]

    def _build_sales(self, candidates: list[Candidate]) -> list[Any]:
        items = self._items(candidates)
        return [
            Sale(item=item, location=self.location, **_given(c.values, "sku")) if c.ok else None
            for c, item in zip(candidates, items, strict=True)
        ]

    def _build_purchases(self, candidates: list[Candidate]) -> list[Any]:
        items, suppliers = self._items(candidates), self._suppliers(candidates)
        named = zip(items, suppliers, strict=True)
        parts = _parts_of({(s.pk, i.pk) for i, s in named if i is not None and s is not None})
        records: list[Any] = []
        for candidate, item, supplier in zip(candidates, items, suppliers, strict=True):
            self._refuse_inactive(candidate, "sku", "item_inactive", item)
            self._refuse_inactive(candidate, "supplier", "supplier_inactive", supplier)
            # A supplier has at most one part for an item, so the pair names it. Linking it applies
            # the owner's rule that no new purchase uses an inactive part (2026-12-23).
            part = parts.get((supplier.pk, item.pk)) if item and supplier else None
            self._refuse_inactive(candidate, "sku", "supplier_part_inactive", part)
            ordered = candidate.values.get("ordered_date")
            received = candidate.values.get("received_date")
            if ordered and received and received < ordered:
                self._reject(candidate, "received_date", "received_before_ordered")
            records.append(
                Purchase(
                    item=item,
                    supplier=supplier,
                    supplier_part=part,
                    location=self.location,
                    **_given(candidate.values, "sku", "supplier"),
                )
                if candidate.ok
                else None
            )
        return records

    def _build_stock(self, candidates: list[Candidate]) -> list[Any]:
        items = self._items(candidates)
        keys = {
            c.row.number: (item.pk, c.values["as_of_date"])
            for c, item in zip(candidates, items, strict=True)
            if item is not None and "as_of_date" in c.values
        }

        def counted(wanted: set[Any]) -> set[Any]:
            if not wanted:
                return set()
            dates = [day for _, day in wanted]
            found: set[Any] = set()
            for chunk in _chunks({item for item, _ in wanted}):
                found.update(
                    StockRecord.objects.filter(
                        location=self.location,
                        item_id__in=chunk,
                        as_of_date__range=(min(dates), max(dates)),
                    )
                    .values_list("item_id", "as_of_date")
                    .iterator()
                )
            return found & wanted

        self._unique(candidates, lambda c: keys.get(c.row.number), "as_of_date", counted)
        return [
            StockRecord(item=item, location=self.location, **_given(c.values, "sku"))
            if c.ok
            else None
            for c, item in zip(candidates, items, strict=True)
        ]

    # ---- the result ----

    def _digest(self, valid: list[tuple[int, TenantOwnedModel]]) -> str:
        """A hash of what will be stored and of what is refused. The commit must reproduce it."""
        digest = hashlib.sha256()
        for number, record in valid:
            digest.update(json.dumps([number, snapshot(record)]).encode())
        for error in self.errors:
            digest.update(json.dumps([error.row, error.column, error.code]).encode())
        return digest.hexdigest()


def _given(values: dict[str, Any], *without: str) -> dict[str, Any]:
    """The values that a record is built from. A blank optional cell is left out, as in an API
    body, so the documented default of the field applies."""
    return {k: v for k, v in values.items() if v is not None and k not in without}


def _parts_of(pairs: set[tuple[int, int]]) -> dict[tuple[int, int], SupplierPart]:
    """The supplier part of each (supplier id, item id) that has one."""
    parts: dict[tuple[int, int], SupplierPart] = {}
    for chunk in _chunks({item for _, item in pairs}):
        for part in SupplierPart.objects.filter(item_id__in=chunk):
            parts[part.supplier_id, part.item_id] = part
    return parts


MODELS: dict[Entity, Any] = {
    Entity.ITEMS: Item,
    Entity.SUPPLIERS: Supplier,
    Entity.SUPPLIER_PARTS: SupplierPart,
    Entity.SALES: Sale,
    Entity.PURCHASES: Purchase,
    Entity.STOCK: StockRecord,
}

_BUILDERS: dict[Entity, Callable[[_Evaluator, list[Candidate]], list[Any]]] = {
    Entity.ITEMS: _Evaluator._build_items,
    Entity.SUPPLIERS: _Evaluator._build_suppliers,
    Entity.SUPPLIER_PARTS: _Evaluator._build_supplier_parts,
    Entity.SALES: _Evaluator._build_sales,
    Entity.PURCHASES: _Evaluator._build_purchases,
    Entity.STOCK: _Evaluator._build_stock,
}
