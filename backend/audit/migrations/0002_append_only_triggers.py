"""Database-level append-only guard: triggers that refuse UPDATE and DELETE.

Layer 2 of three (see audit/models.py). Triggers fire for every database role,
including the table owner, which is why they are the defence that works even when
the application connects with a single, all-powerful role. Postgres also blocks
TRUNCATE. SQLite (local tests) gets the equivalent UPDATE and DELETE triggers.
Any other database vendor fails the migration loudly rather than going unprotected.
"""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

TABLE = "audit_auditevent"
MESSAGE = "audit_auditevent is append-only: UPDATE, DELETE and TRUNCATE are not allowed"

POSTGRES_FORWARD = [
    f"""
    CREATE FUNCTION audit_auditevent_refuse() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'restrict_violation';
    END;
    $$
    """,
    f"""
    CREATE TRIGGER audit_auditevent_no_update_delete
    BEFORE UPDATE OR DELETE ON {TABLE}
    FOR EACH ROW EXECUTE FUNCTION audit_auditevent_refuse()
    """,
    f"""
    CREATE TRIGGER audit_auditevent_no_truncate
    BEFORE TRUNCATE ON {TABLE}
    FOR EACH STATEMENT EXECUTE FUNCTION audit_auditevent_refuse()
    """,
]
POSTGRES_REVERSE = [
    f"DROP TRIGGER audit_auditevent_no_truncate ON {TABLE}",
    f"DROP TRIGGER audit_auditevent_no_update_delete ON {TABLE}",
    "DROP FUNCTION audit_auditevent_refuse()",
]
SQLITE_FORWARD = [
    f"""
    CREATE TRIGGER audit_auditevent_no_update BEFORE UPDATE ON {TABLE}
    BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
    """,
    f"""
    CREATE TRIGGER audit_auditevent_no_delete BEFORE DELETE ON {TABLE}
    BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
    """,
]
SQLITE_FORWARD.append(
    # INSERT OR REPLACE deletes the old row without firing DELETE triggers
    # (unless PRAGMA recursive_triggers is on); refuse any insert onto an existing id.
    f"""
    CREATE TRIGGER audit_auditevent_no_replace BEFORE INSERT ON {TABLE}
    WHEN NEW.id IS NOT NULL AND EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id)
    BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
    """  # noqa: S608
)
SQLITE_REVERSE = [
    "DROP TRIGGER audit_auditevent_no_replace",
    "DROP TRIGGER audit_auditevent_no_delete",
    "DROP TRIGGER audit_auditevent_no_update",
]


def _run(schema_editor: BaseDatabaseSchemaEditor, postgres: list[str], sqlite: list[str]) -> None:
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        statements = postgres
    elif vendor == "sqlite":
        statements = sqlite
    else:
        raise NotImplementedError(
            f"No append-only trigger for database vendor {vendor!r}; refusing to leave "
            "the audit table unprotected."
        )
    for statement in statements:
        schema_editor.execute(statement)


def create_triggers(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _run(schema_editor, POSTGRES_FORWARD, SQLITE_FORWARD)


def drop_triggers(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _run(schema_editor, POSTGRES_REVERSE, SQLITE_REVERSE)


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [migrations.RunPython(create_triggers, drop_triggers)]
