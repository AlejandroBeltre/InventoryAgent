"""Soft delete (S2-22): the marker, uniqueness among live rows, and the live-parent trigger.

Expand only: a nullable column and three rebuilt unique indexes. Reversing refuses while deleted
rows exist.
"""

from django.db import migrations, models

from catalog.migrations._soft_delete import live_parent_triggers, refuse_reverse_with_deleted_rows


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0005_decimal_quantities"),
        ("tenants", "0002_mfa"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="item",
            name="uniq_item_tenant_sku",
        ),
        migrations.RemoveConstraint(
            model_name="supplier",
            name="uniq_supplier_tenant_name",
        ),
        migrations.RemoveConstraint(
            model_name="supplierpart",
            name="uniq_supplierpart_tenant_supplier_item",
        ),
        migrations.AddField(
            model_name="item",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="supplier",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="supplierpart",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddConstraint(
            model_name="item",
            constraint=models.UniqueConstraint(
                condition=models.Q(("deleted_at__isnull", True)),
                fields=("tenant", "sku"),
                name="uniq_item_tenant_sku",
                violation_error_code="unique",
                violation_error_message="An item with this SKU already exists.",
            ),
        ),
        migrations.AddConstraint(
            model_name="supplier",
            constraint=models.UniqueConstraint(
                condition=models.Q(("deleted_at__isnull", True)),
                fields=("tenant", "name"),
                name="uniq_supplier_tenant_name",
                violation_error_code="unique",
                violation_error_message="A supplier with this name already exists.",
            ),
        ),
        migrations.AddConstraint(
            model_name="supplierpart",
            constraint=models.UniqueConstraint(
                condition=models.Q(("deleted_at__isnull", True)),
                fields=("tenant", "supplier", "item"),
                name="uniq_supplierpart_tenant_supplier_item",
                violation_error_code="unique",
                violation_error_message="This supplier already has a part for this item.",
            ),
        ),
        live_parent_triggers(
            {
                "catalog_supplierpart": [
                    ("item_id", "catalog_item"),
                    ("supplier_id", "catalog_supplier"),
                ]
            }
        ),
        refuse_reverse_with_deleted_rows("catalog", ["Item", "Supplier", "SupplierPart"]),
    ]
