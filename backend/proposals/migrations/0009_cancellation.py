"""Cancellations of approved and ordered proposals, and the trigger of the states made again.

The trigger now allows `ordered` to `cancelled`, and refuses to cancel an approved or an ordered
proposal that has no Cancellation from that state.
"""

from importlib import import_module
from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger

states: Any = import_module("proposals.migrations.0003_states")

TABLE = states.TABLE
TRIGGER = states.TRIGGER
MOVES = [*states.MOVES, ("ordered", "cancelled")]
UNRECORDED = "an approved or ordered proposal is cancelled only with a record of who and why"
_UNRECORDED_WHEN = """
    NEW.state = 'cancelled' AND OLD.state IN ('approved', 'ordered') AND NOT EXISTS (
        SELECT 1 FROM proposals_cancellation
        WHERE proposal_id = NEW.id AND cancelled_from = OLD.state
    )
"""


def create_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    states.drop_trigger(apps, schema_editor)
    moves = ", ".join(f"('{old}', '{new}')" for old, new in MOVES)
    if schema_editor.connection.vendor == "postgresql":
        statements = [
            f"""
            CREATE FUNCTION {TRIGGER}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'INSERT' THEN
                    IF NEW.state <> 'proposed' THEN
                        RAISE EXCEPTION 'a proposal starts as proposed, not %%', NEW.state
                            USING ERRCODE = 'check_violation';
                    END IF;
                ELSIF NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN ({moves}) THEN
                    RAISE EXCEPTION 'a proposal cannot go from %% to %%', OLD.state, NEW.state
                        USING ERRCODE = 'check_violation';
                ELSIF {_UNRECORDED_WHEN} THEN
                    RAISE EXCEPTION '{UNRECORDED}' USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            END;
            $$
            """,
            f"""
            CREATE TRIGGER {TRIGGER} BEFORE INSERT OR UPDATE ON {TABLE}
            FOR EACH ROW EXECUTE FUNCTION {TRIGGER}()
            """,
        ]
    else:
        statements = [
            f"""
            CREATE TRIGGER {TRIGGER}_insert BEFORE INSERT ON {TABLE}
            WHEN NEW.state <> 'proposed'
            BEGIN SELECT RAISE(ABORT, 'a proposal starts as proposed'); END
            """,
            f"""
            CREATE TRIGGER {TRIGGER}_update BEFORE UPDATE ON {TABLE}
            WHEN NEW.state <> OLD.state
            BEGIN
                SELECT RAISE(ABORT, 'a proposal cannot go from its state to that one')
                WHERE (OLD.state, NEW.state) NOT IN (VALUES {moves});
                SELECT RAISE(ABORT, '{UNRECORDED}') WHERE {_UNRECORDED_WHEN};
            END
            """,  # noqa: S608
        ]
    for statement in statements:
        schema_editor.execute(statement)


def restore_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    states.drop_trigger(apps, schema_editor)
    states.create_trigger(apps, schema_editor)


def refuse_to_lose_records(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Going back drops the cancellations, which are a permanent record."""
    if apps.get_model("proposals", "Cancellation")._base_manager.exists():
        raise RuntimeError("Refusing to reverse: it would erase the records of Cancellation.")


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0008_decisions"),
        ("tenants", "0006_exchange_rate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Cancellation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "cancelled_from",
                    models.CharField(
                        choices=[("approved", "approved"), ("ordered", "ordered")], max_length=20
                    ),
                ),
                ("content_hash", models.CharField(max_length=80)),
                ("cancelled_at", models.DateTimeField()),
                ("reason", models.TextField(max_length=1000)),
                (
                    "cancelled_by",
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
                        related_name="cancellations",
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
                        fields=("tenant", "proposal"), name="uniq_cancellation_proposal"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("cancelled_from__in", ["approved", "ordered"])),
                        name="cancellation_from_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("content_hash", ""), _negated=True),
                            models.Q(("reason", ""), _negated=True),
                        ),
                        name="cancellation_hash_and_reason",
                    ),
                ],
            },
        ),
        migrations.RunPython(create_trigger, restore_trigger),
        never_changes_trigger("proposals_cancellation"),
        # Last, so that it runs first on the way back.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_lose_records),
    ]
