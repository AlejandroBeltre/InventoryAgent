"""The reference of an order that was placed with the supplier, and the stored PDFs (S5-08).

The database checks that they agree with the proposal, as migration 0011 does for the decisions. The
triggers of 0009 and 0011 stay as they are.

1. `approved` to `ordered` needs a Placement of the same tenant.
2. Both records belong to the tenant of their proposal.
3. Only an ordered or a cancelled proposal has a Placement. Checked when the transaction ends,
   because the Placement comes first. Not on SQLite, which cannot do that.
"""

from importlib import import_module
from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger

records: Any = import_module("proposals.migrations.0011_decision_records")

TABLE = records.PROPOSAL
PLACEMENT = "proposals_placement"
TRIGGER = "proposals_proposal_placed"
UNPLACED = "an approved proposal is marked as ordered only with a record of who and the reference"
_UNPLACED_WHEN = """
    NEW.state = 'ordered' AND OLD.state = 'approved' AND NOT EXISTS (
        SELECT 1 FROM proposals_placement
        WHERE proposal_id = NEW.id AND tenant_id = NEW.tenant_id
    )
"""


TENANT_TABLES = (PLACEMENT, "proposals_orderdocument")
_OTHER_TENANT_WHEN = f"NEW.tenant_id <> (SELECT tenant_id FROM {TABLE} WHERE id = NEW.proposal_id)"  # noqa: S608
OTHER_TENANT = "a record of an order belongs to the tenant of its proposal"
FITS_STATE = "proposals_placement_fits_state"
NOT_ORDERED = "only an ordered or cancelled proposal has a placement"


def create_record_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    postgres = schema_editor.connection.vendor == "postgresql"
    for table in TENANT_TABLES:
        name = f"{table}_tenant"
        if postgres:
            schema_editor.execute(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF {_OTHER_TENANT_WHEN} THEN
                        RAISE EXCEPTION '{OTHER_TENANT}' USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NULL;
                END;
                $$
            """)
            schema_editor.execute(f"""
                CREATE TRIGGER {name} AFTER INSERT ON {table}
                FOR EACH ROW EXECUTE FUNCTION {name}()
            """)
        else:
            schema_editor.execute(f"""
                CREATE TRIGGER {name} AFTER INSERT ON {table} WHEN {_OTHER_TENANT_WHEN}
                BEGIN SELECT RAISE(ABORT, '{OTHER_TENANT}'); END
            """)
    if not postgres:
        return
    schema_editor.execute(f"""
        CREATE FUNCTION {FITS_STATE}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM {TABLE}
                WHERE id = NEW.proposal_id AND state IN ('ordered', 'cancelled')
            ) THEN
                RAISE EXCEPTION '{NOT_ORDERED}' USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NULL;
        END;
        $$
    """)  # noqa: S608
    schema_editor.execute(f"""
        CREATE CONSTRAINT TRIGGER {FITS_STATE} AFTER INSERT ON {PLACEMENT}
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {FITS_STATE}()
    """)


def drop_record_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    postgres = schema_editor.connection.vendor == "postgresql"
    names = [(table, f"{table}_tenant") for table in TENANT_TABLES]
    if postgres:
        names.append((PLACEMENT, FITS_STATE))
    for table, name in names:
        schema_editor.execute(f"DROP TRIGGER {name}" + (f" ON {table}" if postgres else ""))
        if postgres:
            schema_editor.execute(f"DROP FUNCTION {name}()")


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
        ("proposals", "0011_decision_records"),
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
        migrations.RunPython(create_record_triggers, drop_record_triggers),
        # Last, so that it runs first on the way back.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_lose_records),
    ]
