"""When a proposal expires, and a trigger that keeps that moment and refuses a later approval.

The proposals that exist get 7 days from their creation, the default on the day of this migration.

SQLite (local tests only) rebuilds the table here, which drops its triggers: those of 0003 are made
again after the rebuild, in both directions.
"""

from datetime import timedelta
from importlib import import_module
from typing import Any

from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

TABLE = "proposals_proposal"
TRIGGER = f"{TABLE}_expiry"
STATES: Any = import_module("proposals.migrations.0003_states")


def triggers_on_sqlite(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "sqlite":
        STATES.parents_on_sqlite(apps, schema_editor)
        STATES.create_trigger(apps, schema_editor)


def backfill(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    apps.get_model("proposals", "Proposal")._base_manager.update(
        expires_at=models.F("created_at") + timedelta(days=7)
    )


def create_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        statements = [
            f"""
            CREATE FUNCTION {TRIGGER}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.expires_at <> OLD.expires_at THEN
                    RAISE EXCEPTION 'the expiry of a proposal cannot change'
                        USING ERRCODE = 'check_violation';
                ELSIF OLD.state = 'proposed' AND NEW.state = 'approved'
                        AND NEW.expires_at <= clock_timestamp() THEN
                    RAISE EXCEPTION 'an expired proposal cannot be approved'
                        USING ERRCODE = 'check_violation';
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
            CREATE TRIGGER {TRIGGER}_fixed BEFORE UPDATE ON {TABLE}
            WHEN NEW.expires_at <> OLD.expires_at
            BEGIN SELECT RAISE(ABORT, 'the expiry of a proposal cannot change'); END
            """,
            f"""
            CREATE TRIGGER {TRIGGER}_approve BEFORE UPDATE ON {TABLE}
            WHEN OLD.state = 'proposed' AND NEW.state = 'approved'
                AND NEW.expires_at <= strftime('%%Y-%%m-%%d %%H:%%M:%%f', 'now')
            BEGIN SELECT RAISE(ABORT, 'an expired proposal cannot be approved'); END
            """,
        ]
    for statement in statements:
        schema_editor.execute(statement, params=())


def drop_trigger(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP TRIGGER {TRIGGER} ON {TABLE}")
        schema_editor.execute(f"DROP FUNCTION {TRIGGER}()")
    else:
        schema_editor.execute(f"DROP TRIGGER {TRIGGER}_fixed")
        schema_editor.execute(f"DROP TRIGGER {TRIGGER}_approve")


class Migration(migrations.Migration):
    dependencies = [("proposals", "0004_risk_check")]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, triggers_on_sqlite),
        migrations.AddField(
            model_name="proposal",
            name="expires_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="proposal",
            name="expires_at",
            field=models.DateTimeField(editable=False),
        ),
        migrations.RunPython(triggers_on_sqlite, migrations.RunPython.noop),
        migrations.RunPython(create_trigger, drop_trigger),
    ]
