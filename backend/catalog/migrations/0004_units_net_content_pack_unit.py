"""S2-21 step 2 of 2: controlled units, net content, supplier pack unit, supplier part is_active.

* Item.unit_of_measure becomes Item.stock_unit (its values were converted by 0003).
* Item.pack_size and its constraint are dropped (the supplier pack lives on SupplierPart).
* Item gets net_content_quantity and net_content_unit (both set or both empty).
* SupplierPart gets pack_unit (required) and is_active. EXISTING rows get pack_unit "pack" and
  is_active true: this default exists only to fill rows that predate this migration (nothing is
  deployed; they are development rows). The model has no default, so new rows must say it.
"""

from __future__ import annotations

from decimal import Decimal

import django.core.validators
from django.db import migrations, models

ALL = [
    "g", "kg", "oz", "lb", "ml", "l", "fl_oz", "gal", "unit", "dozen",
    "bag", "sack", "box", "bottle", "can", "pack", "bar", "jar", "pallet",
]  # fmt: skip
NET = ["g", "kg", "oz", "lb", "ml", "l", "fl_oz", "gal"]
PACKAGING = ["bag", "sack", "box", "bottle", "can", "pack", "bar", "jar", "pallet"]


def choices(codes: list[str]) -> list[tuple[str, str]]:
    return [(c, c) for c in codes]


class Migration(migrations.Migration):
    dependencies = [("catalog", "0003_convert_unit_of_measure_data")]

    operations = [
        migrations.RenameField("item", "unit_of_measure", "stock_unit"),
        migrations.AlterField(
            "item",
            "stock_unit",
            models.CharField(max_length=20, choices=choices(ALL)),
        ),
        migrations.RemoveConstraint("item", "item_pack_size_gte_1"),
        migrations.RemoveField("item", "pack_size"),
        migrations.AddField(
            "item",
            "net_content_quantity",
            models.DecimalField(
                max_digits=12,
                decimal_places=3,
                null=True,
                blank=True,
                validators=[django.core.validators.MinValueValidator(Decimal("0.001"))],
            ),
        ),
        migrations.AddField(
            "item",
            "net_content_unit",
            models.CharField(max_length=20, choices=choices(NET), null=True, blank=True),
        ),
        migrations.AddConstraint(
            "item",
            models.CheckConstraint(
                condition=models.Q(stock_unit__in=ALL), name="item_stock_unit_valid"
            ),
        ),
        migrations.AddConstraint(
            "item",
            models.CheckConstraint(
                condition=models.Q(net_content_quantity__isnull=True, net_content_unit__isnull=True)
                | models.Q(
                    net_content_quantity__isnull=False,
                    net_content_quantity__gt=0,
                    net_content_unit__isnull=False,
                    net_content_unit__in=NET,
                ),
                name="item_net_content_both_or_neither",
            ),
        ),
        migrations.AddField(
            "supplierpart",
            "pack_unit",
            models.CharField(max_length=20, choices=choices(PACKAGING), default="pack"),
            preserve_default=False,
        ),
        migrations.AddField(
            "supplierpart",
            "is_active",
            models.BooleanField(default=True),
        ),
        migrations.AddConstraint(
            "supplierpart",
            models.CheckConstraint(
                condition=models.Q(pack_unit__in=PACKAGING), name="supplierpart_pack_unit_packaging"
            ),
        ),
    ]
