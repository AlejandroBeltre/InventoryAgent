"""The plan reason DATA_OUTDATED: an item whose data stopped gets no plan (S4-14).

SQLite (local tests only) rebuilds the plans table here, which drops its triggers: they are made
again after the rebuild, in both directions. The trigger of the proposal lines reads this table.
"""

from typing import Any

from catalog.migrations._soft_delete import live_parent_triggers, sqlite_parent_rebuild
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger

TABLE = "proposals_itemplan"
PARENTS: Any = live_parent_triggers(
    {
        TABLE: [
            ("supplier_part_id", "catalog_supplierpart"),
            ("item_id", "catalog_item"),
            ("forecast_id", "forecasts_forecast"),
        ]
    }
)
before, after = sqlite_parent_rebuild()


def triggers_on_sqlite(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        PARENTS.code(apps, schema_editor)
        never_changes_trigger(TABLE).code(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_min_max_rule"),
        ("forecasts", "0007_run_last_sales_date"),
        ("proposals", "0001_initial"),
        ("tenants", "0006_exchange_rate"),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, triggers_on_sqlite),
        before,
        migrations.RemoveConstraint(
            model_name="itemplan",
            name="itemplan_reason_valid",
        ),
        migrations.AlterField(
            model_name="itemplan",
            name="reason",
            field=models.CharField(
                choices=[
                    ("BELOW_REORDER_POINT", "BELOW_REORDER_POINT"),
                    ("ENOUGH_STOCK", "ENOUGH_STOCK"),
                    ("NO_DEMAND_EXPECTED", "NO_DEMAND_EXPECTED"),
                    ("NO_FORECAST", "NO_FORECAST"),
                    ("FORECAST_TOO_SHORT", "FORECAST_TOO_SHORT"),
                    ("STOCK_UNKNOWN", "STOCK_UNKNOWN"),
                    ("STOCK_OUTDATED", "STOCK_OUTDATED"),
                    ("FORECAST_FAILED", "FORECAST_FAILED"),
                    ("DATA_OUTDATED", "DATA_OUTDATED"),
                    ("NOT_IN_RUN", "NOT_IN_RUN"),
                    ("NO_SUPPLIER", "NO_SUPPLIER"),
                    ("NEGATIVE_STOCK", "NEGATIVE_STOCK"),
                    ("BELOW_MINIMUM", "BELOW_MINIMUM"),
                    ("CALCULATION_FAILED", "CALCULATION_FAILED"),
                ],
                max_length=40,
            ),
        ),
        migrations.AddConstraint(
            model_name="itemplan",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "reason__in",
                        [
                            "BELOW_REORDER_POINT",
                            "ENOUGH_STOCK",
                            "NO_DEMAND_EXPECTED",
                            "NO_FORECAST",
                            "FORECAST_TOO_SHORT",
                            "STOCK_UNKNOWN",
                            "STOCK_OUTDATED",
                            "FORECAST_FAILED",
                            "DATA_OUTDATED",
                            "NOT_IN_RUN",
                            "NO_SUPPLIER",
                            "NEGATIVE_STOCK",
                            "BELOW_MINIMUM",
                            "CALCULATION_FAILED",
                        ],
                    )
                ),
                name="itemplan_reason_valid",
            ),
        ),
        after,
        migrations.RunPython(triggers_on_sqlite, migrations.RunPython.noop),
    ]
