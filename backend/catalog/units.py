"""The controlled list of units of measure (owner decision 2026-12-21, option A).

Defined in code, not in a tenant table, so no tenant can invent a second spelling of "kilogram".
Codes are stable, lowercase and ASCII: they are what the database and the API store. Names and
abbreviations are translated (rule 7) and shown in the request language; names have a singular
and a plural form through ngettext so labels such as "10 bolsas por caja" / "10 bags per box"
read correctly.

Three different things use this list (they must not be confused):

* `Item.stock_unit`: the unit in which stock is counted and ordered. Any unit of the list.
* `Item.net_content_unit`: what one stock unit contains ("5 lb" in a bag of rice). A WEIGHT or
  VOLUME unit only.
* `SupplierPart.pack_unit`: how the supplier ships stock units ("10 bags per BOX"). A PACKAGING
  unit only.

No conversion between units (lb to kg) exists; units of one kind are not interchangeable here.

Adding a unit means adding a member to `UnitCode`, one entry in `UNITS` and a migration (the
database CheckConstraints list the codes).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from django.db import models
from django.utils.translation import gettext as _
from django.utils.translation import ngettext


class UnitKind(StrEnum):
    WEIGHT = "weight"
    VOLUME = "volume"
    COUNT = "count"
    PACKAGING = "packaging"


class UnitCode(models.TextChoices):
    G = "g"
    KG = "kg"
    OZ = "oz"
    LB = "lb"
    ML = "ml"
    L = "l"
    FL_OZ = "fl_oz"
    GAL = "gal"
    UNIT = "unit"
    DOZEN = "dozen"
    BAG = "bag"
    SACK = "sack"
    BOX = "box"
    BOTTLE = "bottle"
    CAN = "can"
    PACK = "pack"
    BAR = "bar"
    JAR = "jar"
    PALLET = "pallet"


@dataclass(frozen=True)
class Unit:
    code: str
    kind: UnitKind
    # name(1) is the singular, name(n) the plural form for n != 1, in the active language.
    name: Callable[[int], str]
    # None for packaging units: the abbreviation is then the singular name.
    abbreviation: Callable[[], str] | None = None

    def label_abbreviation(self) -> str:
        return self.abbreviation() if self.abbreviation is not None else self.name(1)


# Each name is its own ngettext call with literal arguments, so the catalogue scanners (and
# makemessages) can see every string.
UNITS: dict[str, Unit] = {
    unit.code: unit
    for unit in (
        Unit("g", UnitKind.WEIGHT, lambda n: ngettext("gram", "grams", n), lambda: _("g")),
        Unit(
            "kg",
            UnitKind.WEIGHT,
            lambda n: ngettext("kilogram", "kilograms", n),
            lambda: _("kg"),
        ),
        Unit("oz", UnitKind.WEIGHT, lambda n: ngettext("ounce", "ounces", n), lambda: _("oz")),
        Unit("lb", UnitKind.WEIGHT, lambda n: ngettext("pound", "pounds", n), lambda: _("lb")),
        Unit(
            "ml",
            UnitKind.VOLUME,
            lambda n: ngettext("millilitre", "millilitres", n),
            lambda: _("mL"),
        ),
        Unit("l", UnitKind.VOLUME, lambda n: ngettext("litre", "litres", n), lambda: _("L")),
        Unit(
            "fl_oz",
            UnitKind.VOLUME,
            lambda n: ngettext("fluid ounce", "fluid ounces", n),
            lambda: _("fl oz"),
        ),
        Unit("gal", UnitKind.VOLUME, lambda n: ngettext("gallon", "gallons", n), lambda: _("gal")),
        Unit(
            "unit",
            UnitKind.COUNT,
            lambda n: ngettext("unit", "units", n),
            lambda: _("unit (abbreviation)"),
        ),
        Unit(
            "dozen",
            UnitKind.COUNT,
            lambda n: ngettext("dozen", "dozens", n),
            lambda: _("doz"),
        ),
        Unit("bag", UnitKind.PACKAGING, lambda n: ngettext("bag", "bags", n)),
        Unit("sack", UnitKind.PACKAGING, lambda n: ngettext("sack", "sacks", n)),
        Unit("box", UnitKind.PACKAGING, lambda n: ngettext("box", "boxes", n)),
        Unit("bottle", UnitKind.PACKAGING, lambda n: ngettext("bottle", "bottles", n)),
        Unit("can", UnitKind.PACKAGING, lambda n: ngettext("can", "cans", n)),
        Unit("pack", UnitKind.PACKAGING, lambda n: ngettext("pack", "packs", n)),
        Unit("bar", UnitKind.PACKAGING, lambda n: ngettext("bar", "bars", n)),
        Unit("jar", UnitKind.PACKAGING, lambda n: ngettext("jar", "jars", n)),
        Unit("pallet", UnitKind.PACKAGING, lambda n: ngettext("pallet", "pallets", n)),
    )
}

ALL_CODES: tuple[str, ...] = tuple(c.value for c in UnitCode)
NET_CONTENT_KINDS = (UnitKind.WEIGHT, UnitKind.VOLUME)


def codes_of(*kinds: UnitKind) -> tuple[str, ...]:
    return tuple(code for code, unit in UNITS.items() if unit.kind in kinds)


NET_CONTENT_CODES = codes_of(*NET_CONTENT_KINDS)
PACKAGING_CODES = codes_of(UnitKind.PACKAGING)


def choices_of(codes: tuple[str, ...]) -> list[tuple[str, str]]:
    """(code, code) pairs for model fields. The label is the code on purpose: the visible,
    translated names come from `GET /api/units/`, and a changing label would churn migrations."""
    return [(code, code) for code in codes]


def format_quantity(value: Decimal) -> str:
    """A decimal without trailing zeros and without an exponent: 5.000 -> "5", 0.250 -> "0.25"."""
    text = format(value.normalize(), "f")
    return text


def pack_label(quantity: Decimal, stock_unit: str, pack_unit: str) -> str:
    """ "10 bags per box" / "10 bolsas por caja", in the active language.

    The singular is for exactly 1. Any other quantity, fractions included, takes the plural in
    both languages: "0.5 bags per box", "2.5 bolsas por caja".
    """
    return _("%(quantity)s %(stock_unit)s per %(pack_unit)s") % {
        "quantity": format_quantity(quantity),
        "stock_unit": UNITS[stock_unit].name(1 if quantity == 1 else 2),
        "pack_unit": UNITS[pack_unit].name(1),
    }


def net_content_label(quantity: Decimal, unit: str) -> str:
    """ "5 lb" / "1.5 L": the quantity and the abbreviation, in the active language."""
    return _("%(quantity)s %(unit)s") % {
        "quantity": format_quantity(quantity),
        "unit": UNITS[unit].label_abbreviation(),
    }
