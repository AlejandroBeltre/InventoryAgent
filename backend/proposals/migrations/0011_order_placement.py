"""The reference of an order that was placed with the supplier, and the stored PDFs (S5-08).

A trigger of its own refuses `approved` to `ordered` without a Placement of the same tenant. The one
of the states (0009) stays as it is.
"""

from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger

TABLE = "proposals_proposal"
TRIGGER = "proposals_proposal_placed"
UNPLACED = "an approved proposal is marked as ordered only with a record of who and the reference"
_UNPLACED_WHEN = """
    NEW.state = 'ordered' AND OLD.state = 'approved' AND NOT EXISTS (
        SELECT 1 FROM proposals_placement
        WHERE proposal_id = NEW.id AND tenant_id = NEW.tenant_id
    )
"""


def create_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        statements = [
            f"""
            CREATE FUNCTION {TRIGGER}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF {_UNPLACED_WHEN} THEN
                    RAISE EXCEPTION '{UNPLACED}' USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            END;
            $$
            """,
            f"""
            CREATE TRIGGER {TRIGGER} BEFORE UPDATE ON {TABLE}
            FOR EACH ROW EXECUTE FUNCTION {TRIGGER}()
            """,
        ]
    else:
        statements = [
            f"""
            CREATE TRIGGER {TRIGGER} BEFORE UPDATE ON {TABLE}
            WHEN {_UNPLACED_WHEN}
            BEGIN SELECT RAISE(ABORT, '{UNPLACED}'); END
            """,  # noqa: S608
        ]
    for statement in statements:
        schema_editor.execute(statement)


def drop_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON {TABLE}")
        schema_editor.execute(f"DROP FUNCTION IF EXISTS {TRIGGER}()")
    else:
        schema_editor.execute(f"DROP TRIGGER IF EXISTS {TRIGGER}")


def refuse_to_lose_records(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Going back drops both tables, which are a permanent record."""
    for name in ("Placement", "OrderDocument"):
        if apps.get_model("proposals", name)._base_manager.exists():
            raise RuntimeError(f"Refusing to reverse: it would erase the records of {name}.")


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0010_justification"),
        ("tenants", "0006_exchange_rate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OrderDocument",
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
                    "state",
                    models.CharField(
                        choices=[("approved", "approved"), ("ordered", "ordered")],
                        max_length=20,
                    ),
                ),
                ("language", models.CharField(max_length=5)),
                ("file_name", models.CharField(max_length=100)),
                ("sha256", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField()),
                (
                    "approval",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="documents",
                        to="proposals.approval",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "proposal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="documents",
                        to="proposals.proposal",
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
                "ordering": ["id"],
                "abstract": False,
                "base_manager_name": "objects",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "file_name"), name="uniq_orderdocument_file"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("state__in", ["approved", "ordered"])),
                        name="orderdocument_state_valid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="Placement",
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
                ("order_reference", models.CharField(max_length=100)),
                ("content_hash", models.CharField(max_length=80)),
                ("placed_at", models.DateTimeField()),
                (
                    "placed_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "proposal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="placements",
                        to="proposals.proposal",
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
                "ordering": ["id"],
                "abstract": False,
                "base_manager_name": "objects",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "proposal"), name="uniq_placement_proposal"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("content_hash", ""), _negated=True),
                            models.Q(("order_reference", ""), _negated=True),
                        ),
                        name="placement_hash_and_reference",
                    ),
                ],
            },
        ),
        never_changes_trigger("proposals_orderdocument"),
        never_changes_trigger("proposals_placement"),
        migrations.RunPython(create_trigger, drop_trigger),
        # Last, so that it runs first on the way back.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_lose_records),
    ]
