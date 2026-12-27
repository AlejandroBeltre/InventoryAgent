"""Synthetic demo tenants: the catalogues, the CSV files, and loading them (S2-10).

The histories come from `engine.synthetic`; this module gives them names, suppliers and prices and
writes them in the format of the import templates. Loading a tenant goes through the same
`evaluate` as an uploaded file, and one refused row stops everything, so demo data can never be
data that the import would not accept.

The names of a catalogue are a tenant's own data, so they are in one language and not translated.
"""

from __future__ import annotations

import csv
import io
import random
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from audit.services import record_created, record_event, record_platform_event
from catalog.services import ensure_default_location
from catalog.units import UNITS, UnitKind
from catalog.views import AUDIT_EXCLUDE
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import translation
from history.services import validate_new_records
from tenants.context import tenant_context
from tenants.models import Tenant

from engine.synthetic import MIN_DAYS, Archetype, SeriesSpec, SyntheticHistory, simulate

from .evaluate import MODELS, evaluate
from .models import Entity, FileFormat
from .services import BATCH, audit_batches
from .templates import csv_template

MIN_WEEKS = MIN_DAYS // 7
MAX_WEEKS = 520
MIN_SKUS = len(Archetype)
MAX_SKUS = 1000
COUNT_WEEKDAY = 6  # stock is counted every Sunday

# In the order in which they must be imported: later files name the records of earlier ones.
FILE_ORDER = (
    Entity.SUPPLIERS,
    Entity.ITEMS,
    Entity.SUPPLIER_PARTS,
    Entity.SALES,
    Entity.PURCHASES,
    Entity.STOCK,
)


@dataclass(frozen=True)
class Product:
    name: str
    stock_unit: str
    pack_unit: str
    pack_size: int
    unit_cost: str
    net_content: tuple[str, str] | None = None
    peak_day: int = 1  # of the year, for a seasonal product


@dataclass(frozen=True)
class Catalog:
    sku_prefix: str
    suppliers: tuple[tuple[str, int], ...]  # name, usual lead time in days
    products: dict[Archetype, tuple[Product, ...]]


CATALOGS: dict[str, Catalog] = {
    "food": Catalog(
        "ALM",
        (
            ("Distribuidora Caribe", 4),
            ("Lácteos del Valle", 3),
            ("Importadora Ñandú", 21),
            ("Agrícola San José", 7),
        ),
        {
            Archetype.STEADY: (
                Product("Arroz selecto 5 lb", "bag", "sack", 10, "2.85", ("5", "lb")),
                Product("Leche entera 1 L", "unit", "box", 12, "0.95", ("1", "l")),
                Product("Aceite de soya 1 gal", "bottle", "box", 4, "7.40", ("1", "gal")),
                Product("Azúcar crema 2 lb", "bag", "sack", 20, "1.10", ("2", "lb")),
                Product("Queso de freír", "kg", "box", 10, "6.25"),
                Product("Pechuga de pollo", "kg", "box", 15, "3.9050"),
                Product("Huevos", "dozen", "box", 15, "1.75"),
                Product("Café molido 1 lb", "pack", "box", 24, "4.60", ("1", "lb")),
            ),
            Archetype.INTERMITTENT: (
                Product("Azafrán 1 g", "jar", "box", 6, "5.80", ("1", "g")),
                Product("Aceite de trufa 250 mL", "bottle", "box", 6, "9.75", ("250", "ml")),
                Product("Harina sin gluten 1 kg", "bag", "box", 8, "4.15", ("1", "kg")),
                Product("Leche de cabra en polvo", "can", "box", 6, "11.30", ("400", "g")),
                Product("Vinagre balsámico añejo", "bottle", "box", 6, "8.20", ("500", "ml")),
                Product("Salsa de pescado", "bottle", "box", 12, "2.95", ("300", "ml")),
                Product("Quinoa roja 500 g", "pack", "box", 10, "3.45", ("500", "g")),
                Product("Pasta de curry", "jar", "box", 12, "2.60", ("200", "g")),
            ),
            Archetype.SEASONAL: (
                Product("Ponche navideño 750 mL", "bottle", "box", 12, "6.90", ("750", "ml"), 350),
                Product("Uvas de Navidad", "kg", "box", 9, "3.35", None, 355),
                Product("Habichuelas para dulce", "bag", "sack", 20, "1.65", ("2", "lb"), 85),
                Product("Helado de coco 1 gal", "unit", "box", 4, "8.10", ("1", "gal"), 205),
                Product("Agua de coco 330 mL", "can", "box", 24, "0.85", ("330", "ml"), 200),
                Product("Turrón de almendra", "bar", "box", 20, "3.10", ("250", "g"), 350),
                Product("Té de jengibre", "pack", "box", 12, "2.05", None, 20),
                Product("Mango de temporada", "lb", "box", 40, "0.75", None, 165),
            ),
        },
    ),
    "retail": Catalog(
        "SHP",
        (
            ("Northwind Supplies", 6),
            ("Harbor Home Goods", 10),
            ("Brightline Imports", 28),
            ("Summit Outdoor", 14),
        ),
        {
            Archetype.STEADY: (
                Product("AA batteries, 4 pack", "pack", "box", 24, "1.90"),
                Product("Dish soap 24 fl oz", "bottle", "box", 12, "1.35", ("24", "fl_oz")),
                Product("LED bulb 60 W", "unit", "box", 10, "0.88"),
                Product("USB-C cable 1 m", "unit", "box", 25, "2.15"),
                Product("Paper towels, 6 rolls", "pack", "pallet", 48, "4.70"),
                Product("Trash bags 13 gal", "box", "pallet", 60, "3.95"),
                Product("Toothpaste 4 oz", "unit", "box", 24, "1.20", ("4", "oz")),
                Product("Dog food 30 lb", "bag", "pallet", 40, "18.40", ("30", "lb")),
            ),
            Archetype.INTERMITTENT: (
                Product("Label printer", "unit", "box", 2, "64.00"),
                Product("Replacement blender jar", "unit", "box", 6, "11.25"),
                Product("Piano lamp", "unit", "box", 2, "27.50"),
                Product("Door hinge set", "pack", "box", 10, "3.65"),
                Product("Watch repair kit", "unit", "box", 5, "9.80"),
                Product("Marine epoxy 8 oz", "can", "box", 6, "12.10", ("8", "oz")),
                Product("Projector screen", "unit", "box", 1, "41.75"),
                Product("Pressure cooker gasket", "unit", "box", 12, "2.45"),
            ),
            Archetype.SEASONAL: (
                Product("Sunscreen SPF 50 6 oz", "bottle", "box", 12, "4.30", ("6", "oz"), 190),
                Product("Beach towel", "unit", "box", 20, "5.60", None, 195),
                Product("String lights 10 m", "unit", "box", 18, "4.85", None, 345),
                Product("Wrapping paper", "pack", "box", 30, "1.55", None, 350),
                Product("Portable fan", "unit", "box", 4, "13.90", None, 200),
                Product("School notebook, 3 pack", "pack", "box", 16, "2.20", None, 230),
                Product("Umbrella", "unit", "box", 24, "3.75", None, 140),
                Product("Hand warmers", "pack", "box", 40, "0.65", None, 15),
            ),
        },
    ),
}


class DemoRefused(Exception):
    """The request cannot be met; nothing was written."""


class DemoRejected(RuntimeError):
    """The import refused a generated row: a defect of this module or of the templates."""


@dataclass(frozen=True)
class DemoItem:
    sku: str
    name: str
    product: Product
    supplier: str
    spec: SeriesSpec
    unit_price: Decimal
    history: SyntheticHistory


@dataclass(frozen=True)
class DemoFile:
    name: str
    entity: Entity
    content: bytes


@dataclass(frozen=True)
class DemoData:
    items: tuple[DemoItem, ...]
    files: tuple[DemoFile, ...]


def generate(
    *, catalog: str, seed: int, skus: int, weeks: int, end_date: date, language: str
) -> DemoData:
    """The files of one demo tenant. Same arguments, same bytes."""
    if not MIN_SKUS <= skus <= MAX_SKUS:
        raise DemoRefused(f"The number of SKUs must be from {MIN_SKUS} to {MAX_SKUS}.")
    if not MIN_WEEKS <= weeks <= MAX_WEEKS:
        raise DemoRefused(f"The number of weeks must be from {MIN_WEEKS} to {MAX_WEEKS}.")
    days = weeks * 7
    start = end_date - timedelta(days=days - 1)
    chosen = CATALOGS[catalog]
    items = tuple(_item(chosen, seed, index, start, days) for index in range(skus))
    rows: dict[Entity, list[list[str]]] = {
        Entity.SUPPLIERS: [[name, "true"] for name, _ in chosen.suppliers],
        Entity.ITEMS: [_item_row(item) for item in items],
        Entity.SUPPLIER_PARTS: [_part_row(item) for item in items],
        # By date, as a client's own export would be.
        Entity.SALES: sorted(row for item in items for row in _sales_rows(item)),
        Entity.PURCHASES: sorted(row for item in items for row in _purchase_rows(item)),
        Entity.STOCK: sorted(row for item in items for row in _stock_rows(item)),
    }
    files: list[DemoFile] = []
    for entity in FILE_ORDER:
        files += _files(entity, rows[entity], len(files) + 1, language)
    return DemoData(items, tuple(files))


def _item(catalog: Catalog, seed: int, index: int, start: date, days: int) -> DemoItem:
    """Item `index`. It depends on the seed and its own number only, so asking for more SKUs keeps
    the first ones as they were."""
    archetype = tuple(Archetype)[index % len(Archetype)]
    turn = index // len(Archetype)  # the item's number within its archetype
    products = catalog.products[archetype]
    product = products[turn % len(products)]
    copy = turn // len(products) + 1
    sku = f"{catalog.sku_prefix}-{index + 1:04d}"
    rng = random.Random(f"{seed}/{sku}/item")  # noqa: S311 (demo data, not a secret)
    supplier, lead_time = catalog.suppliers[int(rng.random() * len(catalog.suppliers))]
    if archetype is Archetype.INTERMITTENT:
        daily_mean = 0.2 + 0.3 * rng.random()
        packs = 1
    else:
        daily_mean = 4 + 26 * rng.random()
        packs = 1 + int(rng.random() * 4)
    spec = SeriesSpec(
        archetype=archetype,
        daily_mean=daily_mean,
        lead_time_days=lead_time,
        moq=Decimal(product.pack_size * packs),
        pack_size=Decimal(product.pack_size),
        fractional=UNITS[product.stock_unit].kind in (UnitKind.WEIGHT, UnitKind.VOLUME),
        peak_day_of_year=product.peak_day,
        inject_stockouts=turn % 3 == 0,  # a third of each archetype, its first item included
    )
    margin = Decimal(125 + int(rng.random() * 36)) / 100
    return DemoItem(
        sku=sku,
        name=product.name if copy == 1 else f"{product.name} ({copy})",
        product=product,
        supplier=supplier,
        spec=spec,
        unit_price=(Decimal(product.unit_cost) * margin).quantize(Decimal("0.01")),
        history=simulate(spec, start=start, days=days, seed=f"{seed}/{sku}"),
    )


# ---- rows, in the column order of the templates --------------------------------------------------


def _item_row(item: DemoItem) -> list[str]:
    quantity, unit = item.product.net_content or ("", "")
    return [item.sku, item.name, item.product.stock_unit, quantity, unit, "true"]


def _part_row(item: DemoItem) -> list[str]:
    spec = item.spec
    return [
        item.supplier,
        item.sku,
        str(spec.moq),
        str(spec.pack_size),
        item.product.pack_unit,
        str(spec.lead_time_days),
        item.product.unit_cost,
        "true",
    ]


def _sales_rows(item: DemoItem) -> Iterator[list[str]]:
    for index, sold in enumerate(item.history.sales):
        if sold:  # a day without sales has no record
            day = item.history.day(index).isoformat()
            yield [day, item.sku, f"{sold:f}", str(item.unit_price)]


def _purchase_rows(item: DemoItem) -> Iterator[list[str]]:
    for purchase in item.history.purchases:
        yield [
            purchase.ordered.isoformat(),
            purchase.received.isoformat() if purchase.received else "",
            item.supplier,
            item.sku,
            f"{purchase.quantity:f}",
            item.product.unit_cost,
        ]


def _stock_rows(item: DemoItem) -> Iterator[list[str]]:
    """A count on the first day and every Sunday, plus a system record on each day the item runs
    out or is back in stock, so that stockouts can be derived to the day."""
    before: Decimal | None = None
    for index, level in enumerate(item.history.on_hand):
        day = item.history.day(index)
        counted = before is None or day.weekday() == COUNT_WEEKDAY
        if counted or (level == 0) != (before == 0):
            source = "count" if counted else "system"
            out = "true" if level == 0 else "false"
            yield [day.isoformat(), item.sku, f"{level:f}", source, out]
        before = level


def _files(entity: Entity, rows: list[list[str]], number: int, language: str) -> list[DemoFile]:
    """One file, or several when there are more rows than one import takes."""
    with translation.override(language):
        header = csv_template(entity)
    size = settings.IMPORT_MAX_ROWS
    parts = [rows[at : at + size] for at in range(0, len(rows), size)]
    files = []
    for offset, part in enumerate(parts):
        out = io.StringIO()
        csv.writer(out).writerows(part)
        suffix = f"-part-{offset + 1}" if len(parts) > 1 else ""
        name = f"{number + offset:02d}-{entity.value.replace('_', '-')}{suffix}.csv"
        files.append(DemoFile(name, entity, header + out.getvalue().encode("utf-8")))
    return files


# ---- the tenant ----------------------------------------------------------------------------------


@transaction.atomic
def create_tenant(*, slug: str, name: str) -> Tenant:
    """A new tenant with its default location and nobody in it. Never touches an existing one."""
    if Tenant.objects.filter(slug=slug).exists():
        raise DemoRefused(f"A tenant with the slug {slug!r} exists already.")
    if re.fullmatch(r"[0-9]+", slug):
        raise DemoRefused("The slug cannot be only digits: it would read as a tenant id.")
    tenant = Tenant(name=name, slug=slug)
    try:
        tenant.full_clean()
    except ValidationError as exc:
        raise DemoRefused(" ".join(exc.messages)) from exc
    tenant.save()
    record_platform_event(event_type="tenant.created", actor=None, target=tenant)
    with tenant_context(tenant):  # saving the tenant has already created its location
        record_created(actor=None, obj=ensure_default_location(tenant), exclude=AUDIT_EXCLUDE)
    return tenant


@transaction.atomic
def load(tenant: Tenant, files: tuple[DemoFile, ...]) -> dict[Entity, int]:
    """Store every row of the files, or nothing. Returns the number of records of each entity.

    Only for a tenant without data: invented history must never mix with a client's own."""
    stored: dict[Entity, int] = {}
    with tenant_context(tenant):
        if any(model.objects.exists() for model in MODELS.values()):
            raise DemoRefused(f"The tenant {tenant.slug!r} already has data.")
        for file in files:
            result = evaluate(
                file.entity, file.content, FileFormat.CSV, max_rows=settings.IMPORT_MAX_ROWS
            )
            if result.errors or result.invalid_rows:
                first = result.errors[0]
                raise DemoRejected(
                    f"{file.name}, row {first.row}, column {first.column!r}: {first.code}"
                )
            records: list[Any] = [record for _, record in result.records]
            validate_new_records(records)
            created = MODELS[file.entity].objects.bulk_create(records, batch_size=BATCH)
            for rows in audit_batches(created):
                record_event(
                    event_type="demo.rows_created",
                    actor=None,
                    payload={"entity": file.entity.value, "rows": rows},
                )
            stored[file.entity] = stored.get(file.entity, 0) + len(created)
    return stored
