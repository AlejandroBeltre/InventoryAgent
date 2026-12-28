"""A trigger for tables whose rows are written once (S3-06, S3-08).

It refuses every update that changes anything but the support deletion mark, whoever runs it.
SQLite is for local tests only.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def never_changes_trigger(table: str) -> migrations.RunPython:
    message = f"{table} rows never change"

    def forwards(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
        connection = schema_editor.connection
        if connection.vendor == "postgresql":
            statements = [
                f"""
                CREATE FUNCTION {table}_no_change() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF to_jsonb(NEW) - 'deleted_at' IS DISTINCT FROM to_jsonb(OLD) - 'deleted_at'
                    THEN
                        RAISE EXCEPTION '{message}' USING ERRCODE = 'restrict_violation';
                    END IF;
                    RETURN NEW;
                END;
                $$
                """,
                f"""
                CREATE TRIGGER {table}_no_change BEFORE UPDATE ON {table}
                FOR EACH ROW EXECUTE FUNCTION {table}_no_change()
                """,
            ]
        elif connection.vendor == "sqlite":
            with connection.cursor() as cursor:
                columns = [
                    c.name for c in connection.introspection.get_table_description(cursor, table)
                ]
            columns = [column for column in columns if column != "deleted_at"]
            statements = [
                f"""
                CREATE TRIGGER {table}_no_change BEFORE UPDATE OF {", ".join(columns)} ON {table}
                BEGIN SELECT RAISE(ABORT, '{message}'); END
                """
            ]
        else:
            raise NotImplementedError(f"No trigger for database vendor {connection.vendor!r}.")
        for statement in statements:
            schema_editor.execute(statement)

    def backwards(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
        if schema_editor.connection.vendor == "postgresql":
            schema_editor.execute(f"DROP TRIGGER {table}_no_change ON {table}")
            schema_editor.execute(f"DROP FUNCTION {table}_no_change()")
        else:
            schema_editor.execute(f"DROP TRIGGER {table}_no_change")

    return migrations.RunPython(forwards, backwards)
