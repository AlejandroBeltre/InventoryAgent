"""DB enforcement: Membership rows change only inside accounts._write_guard.service_writes().

Triggers refuse INSERT, UPDATE and DELETE on accounts_membership unless the
transaction-scoped flag set by service_writes() is present (see _write_guard).
Migration 0005 (tenant_id and user_id immutable) stays and still applies on top.

Vendor-checked like audit 0002. Honest scope:
- PostgreSQL: the flag is `app.membership_service_write` = the current txid, set with
  set_config(..., true) (SET LOCAL). Anyone able to run arbitrary SQL can set it too;
  the trigger stops every path that does not know about it (raw UPDATE/INSERT/DELETE,
  QuerySet(Membership), ContentType or registry models, plain Managers), not a
  malicious holder of a database connection. TRUNCATE is NOT blocked (the test flush
  needs it); the application role should not hold TRUNCATE.
- SQLite (local tests only): the flag is a row in accounts_membership_write_flag, an
  ordinary table, so it proves the same code paths but is weaker: any statement on the
  same connection can insert the row. A table rebuild of accounts_membership drops the
  triggers; a migration that remakes it must recreate them.
Data migrations or fixtures that touch memberships must run inside service_writes().
"""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

TABLE = "accounts_membership"
FLAG_TABLE = "accounts_membership_write_flag"
MESSAGE = "accounts_membership can only be written through accounts.services"

POSTGRES_FORWARD = [
    f"""
    CREATE FUNCTION accounts_membership_service_only() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF current_setting('app.membership_service_write', true)
               IS DISTINCT FROM txid_current()::text THEN
            RAISE EXCEPTION '{MESSAGE}' USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    f"""
    CREATE TRIGGER accounts_membership_service_only
    BEFORE INSERT OR UPDATE OR DELETE ON {TABLE}
    FOR EACH ROW EXECUTE FUNCTION accounts_membership_service_only()
    """,
]
POSTGRES_REVERSE = [
    f"DROP TRIGGER accounts_membership_service_only ON {TABLE}",
    "DROP FUNCTION accounts_membership_service_only()",
]
SQLITE_FORWARD = [
    f"CREATE TABLE {FLAG_TABLE} (id INTEGER PRIMARY KEY CHECK (id = 1))",
    *[
        f"""
        CREATE TRIGGER accounts_membership_service_only_{op.lower()}
        BEFORE {op} ON {TABLE}
        WHEN NOT EXISTS (SELECT 1 FROM {FLAG_TABLE})
        BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END
        """  # noqa: S608
        for op in ("INSERT", "UPDATE", "DELETE")
    ],
]
SQLITE_REVERSE = [
    "DROP TRIGGER accounts_membership_service_only_delete",
    "DROP TRIGGER accounts_membership_service_only_update",
    "DROP TRIGGER accounts_membership_service_only_insert",
    f"DROP TABLE {FLAG_TABLE}",
]


def _run(schema_editor: BaseDatabaseSchemaEditor, postgres: list[str], sqlite: list[str]) -> None:
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        statements = postgres
    elif vendor == "sqlite":
        statements = sqlite
    else:
        raise NotImplementedError(
            f"No membership write trigger for database vendor {vendor!r}; refusing to "
            "leave the membership table unprotected."
        )
    for statement in statements:
        schema_editor.execute(statement)


def forwards(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _run(schema_editor, POSTGRES_FORWARD, SQLITE_FORWARD)


def backwards(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _run(schema_editor, POSTGRES_REVERSE, SQLITE_REVERSE)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0005_membership_immutable_trigger")]
    operations = [migrations.RunPython(forwards, backwards)]
