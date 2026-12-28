"""Why a forecast has its model, and the backtest that decided it (S4-01).

A live forecast may not point at a deleted backtest, so the live-parent trigger gets a second
parent. SQLite (local tests only) rebuilds the forecasts table here, which drops its triggers: they
are made again after the rebuild, in both directions.
"""

from typing import Any

import django.db.models.deletion
from catalog.migrations._soft_delete import live_parent_triggers
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

from forecasts.migrations._never_changes import never_changes_trigger

TABLE = "forecasts_forecast"
ITEM = ("item_id", "catalog_item")
BEFORE: Any = live_parent_triggers({TABLE: [ITEM]})
# In lock order (accounts/locking.py).
AFTER: Any = live_parent_triggers({TABLE: [ITEM, ("backtest_id", "forecasts_backtest")]})


def two_parents(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        never_changes_trigger(TABLE).code(apps, schema_editor)
    else:
        BEFORE.reverse_code(apps, schema_editor)
    AFTER.code(apps, schema_editor)


def one_parent(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "sqlite":
        AFTER.reverse_code(apps, schema_editor)
        BEFORE.code(apps, schema_editor)


def one_parent_on_sqlite(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        never_changes_trigger(TABLE).code(apps, schema_editor)
        BEFORE.code(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_soft_delete"),
        ("forecasts", "0003_forecast_runs"),
        ("tenants", "0004_chronos2"),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, one_parent_on_sqlite),
        migrations.RemoveConstraint(
            model_name="forecast",
            name="forecast_only_from_tier_1",
        ),
        migrations.AddField(
            model_name="forecast",
            name="backtest",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="forecasts",
                to="forecasts.backtest",
            ),
        ),
        migrations.AddField(
            model_name="forecast",
            name="baseline_error",
            field=models.DecimalField(decimal_places=6, max_digits=24, null=True),
        ),
        migrations.AddField(
            model_name="forecast",
            name="model_choice",
            field=models.CharField(
                blank=True,
                choices=[
                    ("TIER_DEFAULT", "TIER_DEFAULT"),
                    ("BACKTEST_NOT_POSSIBLE", "BACKTEST_NOT_POSSIBLE"),
                    ("BEST_BACKTEST", "BEST_BACKTEST"),
                    ("BASELINE_NOT_BEATEN", "BASELINE_NOT_BEATEN"),
                ],
                max_length=30,
            ),
        ),
        migrations.AddField(
            model_name="forecast",
            name="model_error",
            field=models.DecimalField(decimal_places=6, max_digits=24, null=True),
        ),
        migrations.AddConstraint(
            model_name="forecast",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("high_level__isnull", True),
                        ("horizon_weeks__isnull", True),
                        ("low_level__isnull", True),
                        ("model_name", ""),
                        ("status", "INSUFFICIENT_DATA"),
                        ("tier", 0),
                        ("tier__isnull", False),
                    ),
                    models.Q(
                        ("high_level__isnull", False),
                        ("horizon_weeks__gte", 1),
                        ("horizon_weeks__isnull", False),
                        ("low_level__isnull", False),
                        ("tier__gte", 1),
                        ("tier__isnull", False),
                        ("tier__lte", 3),
                        models.Q(
                            models.Q(("model_name", ""), _negated=True),
                            ("status", "FAILED"),
                            _connector="OR",
                        ),
                    ),
                    models.Q(
                        ("high_level__isnull", True),
                        ("horizon_weeks__isnull", True),
                        ("low_level__isnull", True),
                        ("model_name", ""),
                        ("status", "FAILED"),
                        ("tier__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="forecast_only_from_tier_1",
            ),
        ),
        migrations.AddConstraint(
            model_name="forecast",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("backtest__isnull", True),
                        ("baseline_error__isnull", True),
                        ("model_choice__in", ["", "TIER_DEFAULT"]),
                        ("model_error__isnull", True),
                    ),
                    models.Q(
                        ("backtest__isnull", False),
                        ("baseline_error__isnull", True),
                        ("model_choice", "BACKTEST_NOT_POSSIBLE"),
                        ("model_error__isnull", True),
                    ),
                    models.Q(
                        ("backtest__isnull", False),
                        ("baseline_error__isnull", False),
                        ("model_choice__in", ["BEST_BACKTEST", "BASELINE_NOT_BEATEN"]),
                        ("model_error__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="forecast_choice_has_its_backtest",
            ),
        ),
        migrations.AddConstraint(
            model_name="forecast",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("model_choice", ""),
                    models.Q(("model_name", ""), _negated=True),
                    _connector="OR",
                ),
                name="forecast_choice_has_a_model",
            ),
        ),
        migrations.RunPython(two_parents, one_parent),
    ]
