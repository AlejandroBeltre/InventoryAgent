"""Decimal quantities (S2-29): SupplierPart.moq and pack_size become numeric(14,3).

Every integer converts exactly. PostgreSQL rewrites each table under an exclusive lock, which is
fine at MVP volume. The last operation does nothing forwards; it runs FIRST when the migration is
reversed and refuses if a stored value would be rounded.
"""

from decimal import Decimal

import django.core.validators
from django.db import migrations, models

import catalog.quantities
from catalog.migrations._lossless_reverse import refuse_lossy_reverse


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0004_units_net_content_pack_unit"),
        ("tenants", "0002_mfa"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="supplierpart",
            name="supplierpart_moq_gte_1",
        ),
        migrations.RemoveConstraint(
            model_name="supplierpart",
            name="supplierpart_pack_size_gte_1",
        ),
        migrations.AlterField(
            model_name="supplierpart",
            name="moq",
            field=catalog.quantities.QuantityField(
                decimal_places=3,
                default=Decimal("1.000"),
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(Decimal("0.001"))],
            ),
        ),
        migrations.AlterField(
            model_name="supplierpart",
            name="pack_size",
            field=catalog.quantities.QuantityField(
                decimal_places=3,
                default=Decimal("1.000"),
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(Decimal("0.001"))],
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierpart",
            constraint=models.CheckConstraint(
                condition=models.Q(("moq__gt", 0), ("moq__lte", Decimal("99999999999.999"))),
                name="supplierpart_moq_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierpart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("pack_size__gt", 0), ("pack_size__lte", Decimal("99999999999.999"))
                ),
                name="supplierpart_pack_size_positive",
            ),
        ),
        migrations.RunPython(
            migrations.RunPython.noop,
            refuse_lossy_reverse("catalog", {"SupplierPart": ("moq", "pack_size")}),
        ),
    ]
