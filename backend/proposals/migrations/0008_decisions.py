"""Rejections, and a trigger that refuses a decision by the creator or an editor of the proposal."""

from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger

REFUSED = "the creator or an editor of a proposal cannot decide on it"
PERSON = {"proposals_approval": "approved_by_id", "proposals_rejection": "rejected_by_id"}


def _involved(person: str) -> str:
    return f"""
        EXISTS (SELECT 1 FROM proposals_proposal
                WHERE id = NEW.proposal_id AND created_by_id = NEW.{person})
        OR EXISTS (SELECT 1 FROM proposals_proposaledit
                   WHERE proposal_id = NEW.proposal_id AND edited_by_id = NEW.{person})
    """  # noqa: S608


def create_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    for table, person in PERSON.items():
        name = f"{table}_another_person"
        if schema_editor.connection.vendor == "postgresql":
            schema_editor.execute(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF {_involved(person)} THEN
                        RAISE EXCEPTION '{REFUSED}' USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NEW;
                END;
                $$
            """)
            schema_editor.execute(f"""
                CREATE TRIGGER {name} BEFORE INSERT ON {table}
                FOR EACH ROW EXECUTE FUNCTION {name}()
            """)
        else:
            schema_editor.execute(f"""
                CREATE TRIGGER {name} BEFORE INSERT ON {table} WHEN {_involved(person)}
                BEGIN SELECT RAISE(ABORT, '{REFUSED}'); END
            """)


def drop_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    for table in PERSON:
        name = f"{table}_another_person"
        if schema_editor.connection.vendor == "postgresql":
            schema_editor.execute(f"DROP TRIGGER {name} ON {table}")
            schema_editor.execute(f"DROP FUNCTION {name}()")
        else:
            schema_editor.execute(f"DROP TRIGGER {name}")


def refuse_to_lose_records(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Going back drops the rejections, which are a permanent record."""
    if apps.get_model("proposals", "Rejection")._base_manager.exists():
        raise RuntimeError("Refusing to reverse: it would erase the records of Rejection.")


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0007_split_and_budget"),
        ("tenants", "0006_exchange_rate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Rejection",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("content_hash", models.CharField(max_length=80)),
                ("rejected_at", models.DateTimeField()),
                ("reason", models.TextField(max_length=1000)),
                (
                    "proposal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="rejections",
                        to="proposals.proposal",
                    ),
                ),
                (
                    "rejected_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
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
                        fields=("tenant", "proposal"), name="uniq_rejection_proposal"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("content_hash", ""), _negated=True),
                            models.Q(("reason", ""), _negated=True),
                        ),
                        name="rejection_hash_and_reason",
                    ),
                ],
            },
        ),
        migrations.RunPython(create_triggers, drop_triggers),
        never_changes_trigger("proposals_rejection"),
        # Last, so that it runs first on the way back.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_lose_records),
    ]
