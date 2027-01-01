"""The trigger functions of the proposal tables always resolve table names the same way (S5-15).

It sets a fixed search_path on every trigger function of a proposals table. PostgreSQL only.

A later migration that creates such a function, or replaces one, sets it again:
`CREATE OR REPLACE FUNCTION` drops the setting. tests/test_approval_integrity.py checks all of them.
"""

from typing import Any

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

SEARCH_PATH = "public, pg_temp"

_FUNCTIONS = r"""
    SELECT DISTINCT t.tgfoid::regprocedure::text
      FROM pg_trigger t
      JOIN pg_class c ON c.oid = t.tgrelid
     WHERE NOT t.tgisinternal
       AND c.relnamespace = 'public'::regnamespace
       AND c.relname LIKE 'proposals\_%'
     ORDER BY 1
"""


def _alter(schema_editor: BaseDatabaseSchemaEditor, change: str) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_FUNCTIONS)
        functions = [name for (name,) in cursor.fetchall()]
    if not functions:
        raise RuntimeError("Found no trigger function on the proposals tables.")
    for name in functions:
        schema_editor.execute(f"ALTER FUNCTION {name} {change}")


def fix(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _alter(schema_editor, f"SET search_path = {SEARCH_PATH}")


def unfix(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _alter(schema_editor, "RESET search_path")


class Migration(migrations.Migration):
    dependencies = [("proposals", "0012_order_placement")]

    operations = [migrations.RunPython(fix, unfix)]
