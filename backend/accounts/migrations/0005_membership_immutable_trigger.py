"""DB backstop: tenant_id and user_id of a membership can never change.

The Python guards (save, update, bulk_update) can be skipped by raw SQL or by code
holding a plain queryset; a trigger cannot. Vendor-checked: PostgreSQL (production
and CI) and SQLite (local tests). No trigger on DELETE: the removal service must
still work. Note for later migrations on SQLite: a table rebuild drops triggers, so
a migration that remakes accounts_membership must recreate this one.
"""

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

POSTGRES_UP = """
CREATE FUNCTION accounts_membership_immutable() RETURNS trigger AS $$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.user_id IS DISTINCT FROM OLD.user_id THEN
        RAISE EXCEPTION 'accounts_membership: tenant_id and user_id are immutable'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER accounts_membership_immutable
    BEFORE UPDATE ON accounts_membership
    FOR EACH ROW EXECUTE FUNCTION accounts_membership_immutable();
"""
POSTGRES_DOWN = """
DROP TRIGGER accounts_membership_immutable ON accounts_membership;
DROP FUNCTION accounts_membership_immutable();
"""
SQLITE_UP = """
CREATE TRIGGER accounts_membership_immutable
BEFORE UPDATE OF tenant_id, user_id ON accounts_membership
WHEN NEW.tenant_id IS NOT OLD.tenant_id OR NEW.user_id IS NOT OLD.user_id
BEGIN
    SELECT RAISE(ABORT, 'accounts_membership: tenant_id and user_id are immutable');
END;
"""
SQLITE_DOWN = "DROP TRIGGER accounts_membership_immutable;"


def _apply(schema_editor: BaseDatabaseSchemaEditor, postgres: str, sqlite: str) -> None:
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute(postgres)
    elif vendor == "sqlite":
        schema_editor.execute(sqlite)
    else:
        raise NotImplementedError(f"No membership immutability trigger for {vendor}")


def forwards(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _apply(schema_editor, POSTGRES_UP, SQLITE_UP)


def backwards(apps: object, schema_editor: BaseDatabaseSchemaEditor) -> None:
    _apply(schema_editor, POSTGRES_DOWN, SQLITE_DOWN)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0004_membership_protect_user")]
    operations = [migrations.RunPython(forwards, backwards)]
