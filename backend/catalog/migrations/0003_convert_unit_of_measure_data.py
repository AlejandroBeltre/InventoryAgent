"""S2-21 step 1 of 2: convert the free-text Item.unit_of_measure to controlled unit codes.

Runs in its own migration (its own transaction) before the schema change in 0004, so PostgreSQL
never has pending trigger events on a table it then alters.

The conversion is an EXPLICIT table of known words (lower-cased, Spanish and English). A value
that is not in the table stops the migration with an error that lists every such value: nothing
is defaulted or guessed. Fix the data (or add the word here on purpose) and run it again. The
migration also reports, on stderr, how many items carry an Item.pack_size other than 1: that
column is dropped in 0004 (the supplier pack now lives on SupplierPart) and its values are lost.

Reverse: the codes are valid free text, so they stay as they are (the original spelling cannot
be recovered).
"""

from __future__ import annotations

import sys
from typing import Any

from django.db import migrations

WORD_TO_CODE: dict[str, str] = {
    # count
    "unidad": "unit",
    "unidades": "unit",
    "unit": "unit",
    "units": "unit",
    "und": "unit",
    "ud": "unit",
    "u": "unit",
    "ea": "unit",
    "each": "unit",
    "pieza": "unit",
    "piezas": "unit",
    "pc": "unit",
    "pcs": "unit",
    "piece": "unit",
    "pieces": "unit",
    "docena": "dozen",
    "docenas": "dozen",
    "dozen": "dozen",
    "dozens": "dozen",
    "doz": "dozen",
    # packaging
    "bolsa": "bag",
    "bolsas": "bag",
    "bag": "bag",
    "bags": "bag",
    "saco": "sack",
    "sacos": "sack",
    "sack": "sack",
    "sacks": "sack",
    "caja": "box",
    "cajas": "box",
    "box": "box",
    "boxes": "box",
    "botella": "bottle",
    "botellas": "bottle",
    "bottle": "bottle",
    "bottles": "bottle",
    "lata": "can",
    "latas": "can",
    "can": "can",
    "cans": "can",
    "paquete": "pack",
    "paquetes": "pack",
    "pack": "pack",
    "packs": "pack",
    "package": "pack",
    "packages": "pack",
    "barra": "bar",
    "barras": "bar",
    "bar": "bar",
    "bars": "bar",
    "frasco": "jar",
    "frascos": "jar",
    "jar": "jar",
    "jars": "jar",
    "pallet": "pallet",
    "pallets": "pallet",
    "palet": "pallet",
    "palets": "pallet",
    "palé": "pallet",
    "palés": "pallet",
    # weight
    "g": "g",
    "gr": "g",
    "gramo": "g",
    "gramos": "g",
    "gram": "g",
    "grams": "g",
    "kg": "kg",
    "kgs": "kg",
    "kilo": "kg",
    "kilos": "kg",
    "kilogramo": "kg",
    "kilogramos": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "oz": "oz",
    "onza": "oz",
    "onzas": "oz",
    "ounce": "oz",
    "ounces": "oz",
    "lb": "lb",
    "lbs": "lb",
    "libra": "lb",
    "libras": "lb",
    "pound": "lb",
    "pounds": "lb",
    # volume
    "ml": "ml",
    "mililitro": "ml",
    "mililitros": "ml",
    "millilitre": "ml",
    "millilitres": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "l": "l",
    "lt": "l",
    "lts": "l",
    "litro": "l",
    "litros": "l",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "fl oz": "fl_oz",
    "fl_oz": "fl_oz",
    "onza fluida": "fl_oz",
    "onzas fluidas": "fl_oz",
    "fluid ounce": "fl_oz",
    "fluid ounces": "fl_oz",
    "gal": "gal",
    "galon": "gal",
    "galón": "gal",
    "galones": "gal",
    "gallon": "gal",
    "gallons": "gal",
}


def convert(apps: Any, schema_editor: Any) -> None:
    item_model = apps.get_model("catalog", "Item")
    items = item_model._base_manager
    unmapped = sorted(
        {
            value
            for value in items.values_list("unit_of_measure", flat=True).distinct()
            if value.lower() not in WORD_TO_CODE
        }
    )
    if unmapped:
        raise RuntimeError(
            "S2-21: Item.unit_of_measure holds values that have no entry in the conversion table "
            f"of catalog/migrations/0003: {unmapped!r}. Nothing was changed. Correct these "
            "values or add the word to WORD_TO_CODE deliberately, then migrate again."
        )
    for word in sorted(set(items.values_list("unit_of_measure", flat=True))):
        items.filter(unit_of_measure=word).update(unit_of_measure=WORD_TO_CODE[word.lower()])
    lost = items.exclude(pack_size=1).count()
    if lost:
        sys.stderr.write(
            f"S2-21: {lost} item(s) had an Item.pack_size other than 1; the column is dropped "
            "in the next migration and those values are not kept.\n"
        )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_backfill_default_locations")]
    operations = [migrations.RunPython(convert, migrations.RunPython.noop)]
