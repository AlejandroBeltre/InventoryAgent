"""Forecasts (S3-06). A row is written once: besides `live_parent_triggers`, a trigger refuses every
update that changes anything but the support deletion mark, whoever runs it.
"""

import django.db.models.deletion
from catalog.migrations._soft_delete import live_parent_triggers
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

TABLE = "forecasts_forecast"
LIVE_PARENTS = live_parent_triggers({TABLE: [("item_id", "catalog_item")]})
MESSAGE = f"{TABLE} rows never change"
POSTGRES = [
    f"""
    CREATE FUNCTION {TABLE}_no_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF to_jsonb(NEW) - 'deleted_at' IS DISTINCT FROM to_jsonb(OLD) - 'deleted_at' THEN
            RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    f"""
    CREATE TRIGGER {TABLE}_no_change BEFORE UPDATE ON {TABLE}
    FOR EACH ROW EXECUTE FUNCTION {TABLE}_no_change()
    """,
]


def create_trigger(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    connection = schema_editor.connection
    if connection.vendor == "postgresql":
        statements = POSTGRES
    elif connection.vendor == "sqlite":  # local tests only
        with connection.cursor() as cursor:
            columns = [
                c.name for c in connection.introspection.get_table_description(cursor, TABLE)
            ]
        columns.remove("deleted_at")
        statements = [
            f"""
            CREATE TRIGGER {TABLE}_no_change BEFORE UPDATE OF {", ".join(columns)} ON {TABLE}
            BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
            """
        ]
    else:
        raise NotImplementedError(f"No trigger for database vendor {connection.vendor!r}.")
    for statement in statements:
        schema_editor.execute(statement)


def drop_trigger(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    schema_editor.execute(
        f"DROP TRIGGER {TABLE}_no_change"
        + (f" ON {TABLE}" if schema_editor.connection.vendor == "postgresql" else "")
    )
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP FUNCTION {TABLE}_no_change()")


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("catalog", "0006_soft_delete"),
        ("tenants", "0003_currency"),
    ]

    operations = [
        migrations.CreateModel(
            name="Forecast",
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
                    "tier",
                    models.PositiveSmallIntegerField(
                        choices=[
                            (0, "MANUAL"),
                            (1, "BASELINE"),
                            (2, "CALIBRATED"),
                            (3, "SEASONAL"),
                        ]
                    ),
                ),
                (
                    "tier_status",
                    models.CharField(
                        choices=[
                            ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
                            ("STALE", "STALE"),
                            ("INCONSISTENT_STOCK", "INCONSISTENT_STOCK"),
                            ("OK", "OK"),
                        ],
                        max_length=30,
                    ),
                ),
                ("tier_reasons", models.JSONField()),
                ("tier_needs", models.JSONField()),
                (
                    "demoted_from",
                    models.PositiveSmallIntegerField(
                        choices=[
                            (0, "MANUAL"),
                            (1, "BASELINE"),
                            (2, "CALIBRATED"),
                            (3, "SEASONAL"),
                        ],
                        null=True,
                    ),
                ),
                ("last_data_date", models.DateField(null=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("OK", "OK"),
                            ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
                            ("FAILED", "FAILED"),
                        ],
                        max_length=30,
                    ),
                ),
                ("message", models.TextField(blank=True)),
                ("model_name", models.CharField(blank=True, max_length=100)),
                ("parameters", models.JSONField(default=dict)),
                ("library_versions", models.JSONField(default=dict)),
                ("horizon_weeks", models.PositiveSmallIntegerField(null=True)),
                ("low_level", models.FloatField(null=True)),
                ("high_level", models.FloatField(null=True)),
                ("periods", models.JSONField(default=list)),
                ("inputs", models.JSONField(default=dict)),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="forecasts",
                        to="catalog.item",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="forecasts",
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
                        name="forecast_latest_idx",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("status__in", ["OK", "INSUFFICIENT_DATA", "FAILED"])),
                        name="forecast_status_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "tier_status__in",
                                [
                                    "INSUFFICIENT_DATA",
                                    "STALE",
                                    "INCONSISTENT_STOCK",
                                    "OK",
                                ],
                            )
                        ),
                        name="forecast_tier_status_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("status", "OK"),
                                models.Q(("periods", []), _negated=True),
                            ),
                            models.Q(
                                models.Q(("status", "OK"), _negated=True),
                                ("periods", []),
                            ),
                            _connector="OR",
                        ),
                        name="forecast_numbers_only_when_ok",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("high_level__isnull", True),
                                ("horizon_weeks__isnull", True),
                                ("low_level__isnull", True),
                                ("model_name", ""),
                                ("status", "INSUFFICIENT_DATA"),
                                ("tier", 0),
                            ),
                            models.Q(
                                ("high_level__isnull", False),
                                ("horizon_weeks__gte", 1),
                                ("horizon_weeks__isnull", False),
                                ("low_level__isnull", False),
                                ("tier__gte", 1),
                                ("tier__lte", 3),
                                models.Q(("model_name", ""), _negated=True),
                            ),
                            _connector="OR",
                        ),
                        name="forecast_only_from_tier_1",
                    ),
                ],
            },
        ),
        LIVE_PARENTS,
        migrations.RunPython(create_trigger, drop_trigger),
    ]
