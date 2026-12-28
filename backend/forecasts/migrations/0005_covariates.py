"""The covariates that a forecast used, and the holiday calendar of its run (S4-02).

SQLite (local tests only) rebuilds the forecasts table here, which drops its triggers: they are made
again after the rebuild, in both directions.
"""

from typing import Any

from catalog.migrations._soft_delete import live_parent_triggers
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

from forecasts.migrations._never_changes import never_changes_trigger

TABLE = "forecasts_forecast"
PARENTS: Any = live_parent_triggers(
    {TABLE: [("item_id", "catalog_item"), ("backtest_id", "forecasts_backtest")]}
)


def triggers_on_sqlite(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        never_changes_trigger(TABLE).code(apps, schema_editor)
        PARENTS.code(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_soft_delete"),
        ("forecasts", "0004_model_choice"),
        ("tenants", "0005_country"),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, triggers_on_sqlite),
        migrations.AddField(
            model_name="forecast",
            name="covariates",
            field=models.JSONField(default=list),
        ),
        migrations.AddField(
            model_name="forecastrun",
            name="holiday_country",
            field=models.CharField(blank=True, max_length=2),
        ),
        migrations.AddConstraint(
            model_name="forecast",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("covariates", []),
                    ("model_choice__in", ["", "BEST_BACKTEST"]),
                    _connector="OR",
                ),
                name="forecast_covariates_won_a_backtest",
            ),
        ),
        migrations.RunPython(triggers_on_sqlite, migrations.RunPython.noop),
    ]
