"""Database side of soft delete (S2-22), shared by the catalog and history migrations.

`live_parent_triggers`: a LIVE row may not start pointing at a deleted parent (insert, change of
the reference, or restore of the row). Support locks a record FOR UPDATE, checks that no live
record uses it and marks it. A child insert that validated the parent just before would still
satisfy the plain foreign key, because the row exists. The trigger reads the parent with FOR KEY
SHARE, which waits for that lock and then sees the marker. It fails as a foreign key violation, so
Django raises IntegrityError and `CatalogViewSet._save` turns it into the normal "does not exist"
400.

A child table without `deleted_at` (a proposal is never deleted) is always live: name it in
`never_deleted`.

SQLite (local tests only) has no row locks; its triggers check the same rule. A later migration
that makes Django rebuild a table on SQLite drops the triggers of that table and must create them
again. If the triggers of other tables read the rebuilt table, wrap it in `sqlite_parent_rebuild`.

`refuse_reverse_with_deleted_rows`: dropping `deleted_at` would bring deleted records back.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

Parents = Sequence[tuple[str, str]]  # (foreign key column, parent table), in lock order


def _message(column: str) -> str:
    return f"{column} points at a deleted or missing record"


def _postgres_create(table: str, parents: Parents, deletable: bool) -> list[str]:
    restored = "OR OLD.deleted_at IS NOT NULL" if deletable else ""
    skip = "IF NEW.deleted_at IS NOT NULL THEN RETURN NEW; END IF;" if deletable else ""
    checks = "".join(
        f"""
        IF NEW.{column} IS NOT NULL AND (
            TG_OP = 'INSERT'
            {restored}
            OR NEW.{column} IS DISTINCT FROM OLD.{column}
        ) THEN
            PERFORM 1 FROM {parent} WHERE id = NEW.{column} AND deleted_at IS NULL FOR KEY SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION '{table}.{_message(column)}'
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
        END IF;
        """  # noqa: S608
        for column, parent in parents
    )
    return [
        f"""
        CREATE FUNCTION {table}_live_parents() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            {skip}
            {checks}
            RETURN NEW;
        END;
        $$
        """,
        f"""
        CREATE TRIGGER {table}_live_parents BEFORE INSERT OR UPDATE ON {table}
        FOR EACH ROW EXECUTE FUNCTION {table}_live_parents()
        """,
    ]


def _postgres_drop(table: str, parents: Parents, deletable: bool) -> list[str]:
    return [
        f"DROP TRIGGER {table}_live_parents ON {table}",
        f"DROP FUNCTION {table}_live_parents()",
    ]


def _sqlite_create(table: str, parents: Parents, deletable: bool) -> list[str]:
    live = "NEW.deleted_at IS NULL AND" if deletable else ""
    return [
        f"""
        CREATE TRIGGER {table}_live_{column}_{op.lower()} BEFORE {op} ON {table}
        WHEN {live} NEW.{column} IS NOT NULL
            AND EXISTS (SELECT 1 FROM {parent} WHERE id = NEW.{column} AND deleted_at IS NOT NULL)
        BEGIN SELECT RAISE(ABORT, '{table}.{_message(column)}'); END
        """  # noqa: S608
        for column, parent in parents
        for op in ("INSERT", "UPDATE")
    ]


def _sqlite_drop(table: str, parents: Parents, deletable: bool) -> list[str]:
    return [
        f"DROP TRIGGER {table}_live_{column}_{op}"
        for column, _parent in parents
        for op in ("insert", "update")
    ]


def live_parent_triggers(
    tables: Mapping[str, Parents], *, never_deleted: Collection[str] = ()
) -> migrations.RunPython:
    builders: dict[str, tuple[Callable[..., list[str]], Callable[..., list[str]]]] = {
        "postgresql": (_postgres_create, _postgres_drop),
        "sqlite": (_sqlite_create, _sqlite_drop),
    }

    def run(schema_editor: BaseDatabaseSchemaEditor, which: int) -> None:
        vendor = schema_editor.connection.vendor
        if vendor not in builders:
            raise NotImplementedError(f"No soft-delete trigger for database vendor {vendor!r}.")
        for table, parents in tables.items():
            for statement in builders[vendor][which](table, parents, table not in never_deleted):
                schema_editor.execute(statement)

    def forwards(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
        run(schema_editor, 0)

    def backwards(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
        run(schema_editor, 1)

    return migrations.RunPython(forwards, backwards)


def sqlite_parent_rebuild() -> tuple[migrations.RunPython, migrations.RunPython]:
    """Place around the operations that change a parent table. Does nothing on PostgreSQL.

    To add a constraint, Django rebuilds the table on SQLite: it drops the old one and renames the
    new one. By default that rename fails, because the triggers of the child tables name a table
    that is missing at that moment. The legacy rename does not look at them, and they work again
    once the table has its name back.
    """

    def switch(value: str) -> Callable[[Any, BaseDatabaseSchemaEditor], None]:
        def run(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
            if schema_editor.connection.vendor == "sqlite":
                schema_editor.execute(f"PRAGMA legacy_alter_table = {value}")

        return run

    on, off = switch("ON"), switch("OFF")
    return migrations.RunPython(on, off), migrations.RunPython(off, on)


def refuse_reverse_with_deleted_rows(
    app_label: str, model_names: Sequence[str]
) -> migrations.RunPython:
    """Place LAST in `operations`: it then runs FIRST on a reverse, before anything is dropped."""

    def backwards(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
        connection = schema_editor.connection
        alias = connection.alias
        if connection.vendor == "postgresql":  # nothing is deleted between the check and the drop
            tables = ", ".join(
                connection.ops.quote_name(apps.get_model(app_label, name)._meta.db_table)
                for name in model_names
            )
            schema_editor.execute(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE")
        found = [
            name
            for name in model_names
            if apps.get_model(app_label, name)
            ._base_manager.using(alias)
            .filter(deleted_at__isnull=False)
            .exists()
        ]
        if found:
            raise RuntimeError(
                f"Refusing to reverse: deleted records exist in {', '.join(found)} and would "
                "become visible again."
            )

    return migrations.RunPython(migrations.RunPython.noop, backwards)
