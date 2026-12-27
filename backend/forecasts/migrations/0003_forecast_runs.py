"""Forecast runs, the run of each forecast, and forecasts that failed before their tier (S3-07).

SQLite (local tests only) rebuilds the forecasts table here, which drops its triggers. They are made
again at the end, and with one more column that never changes.
"""

from typing import Any

import django.db.models.deletion
from catalog.migrations._soft_delete import live_parent_triggers
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

from forecasts.migrations._never_changes import never_changes_trigger

TABLE = "forecasts_forecast"


def restore_sqlite_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        for triggers in (
            live_parent_triggers({TABLE: [("item_id", "catalog_item")]}),
            never_changes_trigger(TABLE),
        ):
            triggers.code(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_soft_delete"),
        ("forecasts", "0002_backtest"),
        ("tenants", "0004_chronos2"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, restore_sqlite_triggers),
        migrations.CreateModel(
            name="ForecastRun",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("queued", "queued"),
                            ("running", "running"),
                            ("succeeded", "succeeded"),
                            ("partial", "partial"),
                            ("failed", "failed"),
                        ],
                        default="queued",
                        max_length=20,
                    ),
                ),
                (
                    "error_code",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("no_default_location", "no_default_location"),
                            ("no_active_items", "no_active_items"),
                            ("no_forecasts", "no_forecasts"),
                            ("run_failed", "run_failed"),
                            ("timed_out", "timed_out"),
                            ("stalled", "stalled"),
                            ("queue_unavailable", "queue_unavailable"),
                        ],
                        max_length=40,
                    ),
                ),
                ("data_cutoff", models.DateField()),
                ("review_period_days", models.PositiveSmallIntegerField()),
                ("total_items", models.PositiveIntegerField(null=True)),
                ("forecast_items", models.PositiveIntegerField(default=0)),
                ("insufficient_items", models.PositiveIntegerField(default=0)),
                ("failed_items", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField()),
                ("started_at", models.DateTimeField(null=True)),
                ("finished_at", models.DateTimeField(null=True)),
                ("heartbeat_at", models.DateTimeField()),
            ],
            options={
                "ordering": ["-id"],
                "abstract": False,
                "base_manager_name": "objects",
            },
        ),
        migrations.RemoveConstraint(
            model_name="forecast",
            name="forecast_tier_status_valid",
        ),
        migrations.RemoveConstraint(
            model_name="forecast",
            name="forecast_only_from_tier_1",
        ),
        migrations.AlterField(
            model_name="forecast",
            name="tier",
            field=models.PositiveSmallIntegerField(
                choices=[
                    (0, "MANUAL"),
                    (1, "BASELINE"),
                    (2, "CALIBRATED"),
                    (3, "SEASONAL"),
                ],
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="forecast",
            name="tier_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
                    ("STALE", "STALE"),
                    ("INCONSISTENT_STOCK", "INCONSISTENT_STOCK"),
                    ("OK", "OK"),
                ],
                max_length=30,
            ),
        ),
        migrations.AddField(
            model_name="forecastrun",
            name="created_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="forecastrun",
            name="tenant",
            field=models.ForeignKey(
                editable=False,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="tenants.tenant",
            ),
        ),
        migrations.AddField(
            model_name="forecast",
            name="run",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="forecasts",
                to="forecasts.forecastrun",
            ),
        ),
        migrations.AddIndex(
            model_name="forecast",
            index=models.Index(fields=["tenant", "run", "status"], name="forecast_run_idx"),
        ),
        migrations.AddConstraint(
            model_name="forecast",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("tier__isnull", False),
                        (
                            "tier_status__in",
                            ["INSUFFICIENT_DATA", "STALE", "INCONSISTENT_STOCK", "OK"],
                        ),
                    ),
                    models.Q(("tier__isnull", True), ("tier_status", "")),
                    _connector="OR",
                ),
                name="forecast_tier_status_valid",
            ),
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
                        models.Q(("model_name", ""), _negated=True),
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
        migrations.AddIndex(
            model_name="forecastrun",
            index=models.Index(fields=["tenant", "-id"], name="forecastrun_recent_idx"),
        ),
        migrations.AddConstraint(
            model_name="forecastrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "status__in",
                        ["queued", "running", "succeeded", "partial", "failed"],
                    )
                ),
                name="forecastrun_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="forecastrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("status", "failed"),
                        (
                            "error_code__in",
                            [
                                "no_default_location",
                                "no_active_items",
                                "no_forecasts",
                                "run_failed",
                                "timed_out",
                                "stalled",
                                "queue_unavailable",
                            ],
                        ),
                    ),
                    models.Q(
                        models.Q(("status", "failed"), _negated=True),
                        ("error_code", ""),
                    ),
                    _connector="OR",
                ),
                name="forecastrun_failed_has_code",
            ),
        ),
        migrations.AddConstraint(
            model_name="forecastrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("finished_at__isnull", True),
                        ("status__in", ("queued", "running")),
                    ),
                    models.Q(
                        models.Q(("status__in", ("queued", "running")), _negated=True),
                        ("finished_at__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="forecastrun_ended_has_time",
            ),
        ),
        migrations.AddConstraint(
            model_name="forecastrun",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status__in", ("queued", "running"))),
                fields=("tenant",),
                name="uniq_forecastrun_one_working_per_tenant",
            ),
        ),
        migrations.RunPython(restore_sqlite_triggers, migrations.RunPython.noop),
    ]
