"""Soft delete (S2-22) for the history records. See catalog 0006.

The purchase trigger reads its parents in the lock order of accounts/locking.py: supplier part,
item, supplier.
"""

from catalog.migrations._soft_delete import live_parent_triggers, refuse_reverse_with_deleted_rows
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_soft_delete"),
        ("history", "0002_decimal_quantities"),
        ("tenants", "0002_mfa"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="stockoutperiod",
            name="uniq_stockoutperiod_tenant_item_location_start",
        ),
        migrations.RemoveConstraint(
            model_name="stockrecord",
            name="uniq_stockrecord_tenant_item_location_date",
        ),
        migrations.AddField(
            model_name="purchase",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="sale",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="stockadjustment",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="stockoutperiod",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="stockrecord",
            name="deleted_at",
            field=models.DateTimeField(blank=True, default=None, editable=False, null=True),
        ),
        migrations.AddConstraint(
            model_name="stockoutperiod",
            constraint=models.UniqueConstraint(
                condition=models.Q(("deleted_at__isnull", True)),
                fields=("tenant", "item", "location", "start_date"),
                name="uniq_stockoutperiod_tenant_item_location_start",
                violation_error_code="unique",
                violation_error_message="A stockout period for this item, location and start date "
                "already exists.",
            ),
        ),
        migrations.AddConstraint(
            model_name="stockrecord",
            constraint=models.UniqueConstraint(
                condition=models.Q(("deleted_at__isnull", True)),
                fields=("tenant", "item", "location", "as_of_date"),
                name="uniq_stockrecord_tenant_item_location_date",
                violation_error_code="unique",
                violation_error_message="A stock count for this item, location and date "
                "already exists.",
            ),
        ),
        live_parent_triggers(
            {
                "history_sale": [("item_id", "catalog_item")],
                "history_purchase": [
                    ("supplier_part_id", "catalog_supplierpart"),
                    ("item_id", "catalog_item"),
                    ("supplier_id", "catalog_supplier"),
                ],
                "history_stockrecord": [("item_id", "catalog_item")],
                "history_stockadjustment": [("item_id", "catalog_item")],
                "history_stockoutperiod": [("item_id", "catalog_item")],
            }
        ),
        refuse_reverse_with_deleted_rows(
            "history", ["Sale", "Purchase", "StockRecord", "StockAdjustment", "StockoutPeriod"]
        ),
    ]
