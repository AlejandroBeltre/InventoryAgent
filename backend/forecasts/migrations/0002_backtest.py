"""Backtests (S3-08). A row is written once, like a forecast."""

import django.db.models.deletion
from catalog.migrations._soft_delete import live_parent_triggers
from django.db import migrations, models

from forecasts.migrations._never_changes import never_changes_trigger

TABLE = "forecasts_backtest"


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_soft_delete"),
        ("forecasts", "0001_initial"),
        ("tenants", "0004_chronos2"),
    ]

    operations = [
        migrations.CreateModel(
            name="Backtest",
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
                    "deleted_at",
                    models.DateTimeField(blank=True, default=None, editable=False, null=True),
                ),
                ("data_cutoff", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("OK", "OK"),
                            ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
                        ],
                        max_length=30,
                    ),
                ),
                ("message", models.TextField(blank=True)),
                ("horizon_weeks", models.PositiveSmallIntegerField()),
                ("low_level", models.FloatField()),
                ("high_level", models.FloatField()),
                ("config", models.JSONField()),
                ("origins", models.JSONField(default=list)),
                (
                    "scale",
                    models.DecimalField(decimal_places=6, max_digits=24, null=True),
                ),
                ("results", models.JSONField(default=list)),
                ("inputs", models.JSONField()),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="backtests",
                        to="catalog.item",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="backtests",
                        to="catalog.location",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="tenants.tenant",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "abstract": False,
                "base_manager_name": "objects",
                "indexes": [
                    models.Index(
                        fields=["tenant", "item", "location", "-created_at"],
                        name="backtest_latest_idx",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("status", "OK"),
                                models.Q(("results", []), _negated=True),
                                models.Q(("origins", []), _negated=True),
                            ),
                            models.Q(
                                ("origins", []),
                                ("results", []),
                                ("scale__isnull", True),
                                ("status", "INSUFFICIENT_DATA"),
                            ),
                            _connector="OR",
                        ),
                        name="backtest_numbers_only_when_ok",
                    )
                ],
            },
        ),
        live_parent_triggers({TABLE: [("item_id", "catalog_item")]}),
        never_changes_trigger(TABLE),
    ]
