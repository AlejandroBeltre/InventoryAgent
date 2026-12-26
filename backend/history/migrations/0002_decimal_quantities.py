"""Decimal quantities (S2-29): sales, purchases, stock counts, adjustments become numeric(14,3).

Every integer converts exactly. PostgreSQL rewrites each table under an exclusive lock, which is
fine at MVP volume. The last operation does nothing forwards; it runs FIRST when the migration is
reversed and refuses if a stored value would be rounded.
"""

from decimal import Decimal

import catalog.quantities
import django.core.validators
from catalog.migrations._lossless_reverse import refuse_lossy_reverse
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0005_decimal_quantities"),
        ("history", "0001_initial"),
        ("tenants", "0002_mfa"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="purchase",
            name="purchase_quantity_gte_1",
        ),
        migrations.RemoveConstraint(
            model_name="sale",
            name="sale_quantity_gte_1",
        ),
        migrations.RemoveConstraint(
            model_name="stockadjustment",
            name="stockadjustment_delta_ne_0",
        ),
        migrations.RemoveConstraint(
            model_name="stockrecord",
            name="stockrecord_on_hand_gte_0",
        ),
        migrations.AlterField(
            model_name="purchase",
            name="quantity",
            field=catalog.quantities.QuantityField(
                decimal_places=3,
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(Decimal("0.001"))],
            ),
        ),
        migrations.AlterField(
            model_name="sale",
            name="quantity",
            field=catalog.quantities.QuantityField(
                decimal_places=3,
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(Decimal("0.001"))],
            ),
        ),
        migrations.AlterField(
            model_name="stockadjustment",
            name="delta",
            field=catalog.quantities.QuantityField(decimal_places=3, max_digits=14),
        ),
        migrations.AlterField(
            model_name="stockrecord",
            name="on_hand",
            field=catalog.quantities.QuantityField(
                decimal_places=3,
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(Decimal("0"))],
            ),
        ),
        migrations.AddConstraint(
            model_name="purchase",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("quantity__gt", 0), ("quantity__lte", Decimal("99999999999.999"))
                ),
                name="purchase_quantity_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="sale",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("quantity__gt", 0), ("quantity__lte", Decimal("99999999999.999"))
                ),
                name="sale_quantity_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="stockadjustment",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("delta", 0), _negated=True),
                    ("delta__gte", Decimal("-99999999999.999")),
                    ("delta__lte", Decimal("99999999999.999")),
                ),
                name="stockadjustment_delta_nonzero",
            ),
        ),
        migrations.AddConstraint(
            model_name="stockrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("on_hand__gte", 0), ("on_hand__lte", Decimal("99999999999.999"))
                ),
                name="stockrecord_on_hand_range",
            ),
        ),
        migrations.RunPython(
            migrations.RunPython.noop,
            refuse_lossy_reverse(
                "history",
                {
                    "Sale": ("quantity",),
                    "Purchase": ("quantity",),
                    "StockRecord": ("on_hand",),
                    "StockAdjustment": ("delta",),
                },
            ),
        ),
    ]
