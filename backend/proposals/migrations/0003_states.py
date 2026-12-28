"""Every state of a proposal, and a trigger that refuses the moves between them that do not exist.

The pairs are those of proposals/states.py on the day of this migration. A test compares the two, so
a new pair needs a migration that makes the trigger again.

SQLite (local tests only) rebuilds the table here, which drops its triggers: the one of its parents
is made again after the rebuild, in both directions.
"""

from typing import Any

from catalog.migrations._soft_delete import live_parent_triggers
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

TABLE = "proposals_proposal"
TRIGGER = f"{TABLE}_state_moves"
STATES = ["proposed", "approved", "rejected", "expired", "cancelled", "ordered"]
MOVES = [
    ("proposed", "approved"),
    ("proposed", "rejected"),
    ("proposed", "expired"),
    ("proposed", "cancelled"),
    ("approved", "ordered"),
    ("approved", "cancelled"),
    ("approved", "proposed"),
]
PARENTS: Any = live_parent_triggers(
    {TABLE: [("supplier_id", "catalog_supplier")]}, never_deleted=(TABLE,)
)


def parents_on_sqlite(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        PARENTS.code(apps, schema_editor)


def create_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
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
            WHEN NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN (VALUES {moves})
            BEGIN SELECT RAISE(ABORT, 'a proposal cannot go from its state to that one'); END
            """,  # noqa: S608
        ]
    for statement in statements:
        schema_editor.execute(statement)


def drop_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP TRIGGER {TRIGGER} ON {TABLE}")
        schema_editor.execute(f"DROP FUNCTION {TRIGGER}()")
    else:
        schema_editor.execute(f"DROP TRIGGER {TRIGGER}_insert")
        schema_editor.execute(f"DROP TRIGGER {TRIGGER}_update")


class Migration(migrations.Migration):
    dependencies = [("proposals", "0002_data_outdated")]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, parents_on_sqlite),
        migrations.RemoveConstraint(model_name="proposal", name="proposal_state_valid"),
        migrations.AddField(
            model_name="proposal",
            name="approved_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AlterField(
            model_name="proposal",
            name="state",
            field=models.CharField(
                choices=[(state, state) for state in STATES], default="proposed", max_length=20
            ),
        ),
        migrations.AddConstraint(
            model_name="proposal",
            constraint=models.CheckConstraint(
                condition=models.Q(("state__in", STATES)), name="proposal_state_valid"
            ),
        ),
        migrations.AddConstraint(
            model_name="proposal",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("approved_at__isnull", False), ("state__in", ["approved", "ordered"])
                    ),
                    models.Q(
                        models.Q(("state__in", ["approved", "ordered"]), _negated=True),
                        ("approved_at__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="proposal_approved_at_with_approval",
            ),
        ),
        migrations.RunPython(parents_on_sqlite, migrations.RunPython.noop),
        migrations.RunPython(create_trigger, drop_trigger),
    ]
