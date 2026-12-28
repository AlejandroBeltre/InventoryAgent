"""Approvals, the revisions of a proposal, and what the database itself refuses about both.

1. Other contents of a proposal in any state but `proposed`, in its row or in its lines. A change of
   the state changes nothing else. This is a list of what MAY change, so a new column is frozen
   until a migration says otherwise.
2. A deleted line.
3. Any change of an approval, except to mark it void once, and any change of an edit.
4. A proposal that is approved or ordered without a valid approval, or has a valid approval in
   another state. Checked when the transaction ends, because two rows change one after the other.

SQLite (local tests only) has no triggers at the end of a transaction, so it does not have the last
one. It rebuilds the tables of proposals and risk checks here, which drops their triggers, so they
are made again.
"""

from importlib import import_module
from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger

states: Any = import_module("proposals.migrations.0003_states")

PROPOSAL = "proposals_proposal"
LINE = "proposals_proposalline"
APPROVAL = "proposals_approval"

FROZEN = "the contents of a proposal change only while it is proposed"
APPROVAL_FROZEN = "an approval never changes, except to be marked void once"
UNAPPROVED = "a proposal is approved or ordered exactly while it has a valid approval"

POSTGRES = [
    f"""
    CREATE FUNCTION {PROPOSAL}_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        may_change text[] := CASE
            WHEN NEW.state <> OLD.state
                THEN ARRAY['state', 'approved_at', 'state_changed_at', 'replaced_by_id']
            WHEN OLD.state = 'proposed' THEN ARRAY['supplier_id', 'revision']
            ELSE ARRAY[]::text[]
        END;
    BEGIN
        IF to_jsonb(NEW) - may_change IS DISTINCT FROM to_jsonb(OLD) - may_change THEN
            RAISE EXCEPTION '{FROZEN}' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    f"""
    CREATE TRIGGER {PROPOSAL}_frozen BEFORE UPDATE ON {PROPOSAL}
    FOR EACH ROW EXECUTE FUNCTION {PROPOSAL}_frozen()
    """,
    # FOR SHARE waits for an approval that is under way, and an approval waits for it.
    f"""
    CREATE FUNCTION {LINE}_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        may_change text[] := ARRAY['supplier_part_id', 'quantity', 'unit_cost', 'removed_at'];
        parent_state text;
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'a line is never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        SELECT state INTO parent_state FROM {PROPOSAL} WHERE id = NEW.proposal_id FOR SHARE;
        IF parent_state <> 'proposed' OR (TG_OP = 'UPDATE' AND (
            OLD.removed_at IS NOT NULL
            OR to_jsonb(NEW) - may_change IS DISTINCT FROM to_jsonb(OLD) - may_change
        )) THEN
            RAISE EXCEPTION '{FROZEN}' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END;
    $$
    """,  # noqa: S608
    f"""
    CREATE TRIGGER {LINE}_frozen BEFORE INSERT OR UPDATE OR DELETE ON {LINE}
    FOR EACH ROW EXECUTE FUNCTION {LINE}_frozen()
    """,
    f"""
    CREATE FUNCTION {APPROVAL}_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF OLD.voided_at IS NOT NULL OR to_jsonb(NEW) - ARRAY['voided_at', 'voided_by_id']
            IS DISTINCT FROM to_jsonb(OLD) - ARRAY['voided_at', 'voided_by_id']
        THEN
            RAISE EXCEPTION '{APPROVAL_FROZEN}' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END;
    $$
    """,
    f"""
    CREATE TRIGGER {APPROVAL}_frozen BEFORE UPDATE ON {APPROVAL}
    FOR EACH ROW EXECUTE FUNCTION {APPROVAL}_frozen()
    """,
    f"""
    CREATE FUNCTION {APPROVAL}_fits_state() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        proposal bigint;
        approved boolean;
        valid boolean;
    BEGIN
        IF TG_TABLE_NAME = '{PROPOSAL}' THEN
            proposal := NEW.id;
        ELSE
            proposal := NEW.proposal_id;
        END IF;
        SELECT state IN ('approved', 'ordered') INTO approved FROM {PROPOSAL} WHERE id = proposal;
        SELECT EXISTS (
            SELECT 1 FROM {APPROVAL} WHERE proposal_id = proposal AND voided_at IS NULL
        ) INTO valid;
        IF approved IS DISTINCT FROM valid THEN
            RAISE EXCEPTION '{UNAPPROVED}' USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NULL;
    END;
    $$
    """,  # noqa: S608
    *(
        f"""
        CREATE CONSTRAINT TRIGGER {table}_approval_fits_state AFTER INSERT OR UPDATE ON {table}
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION {APPROVAL}_fits_state()
        """
        for table in (PROPOSAL, APPROVAL)
    ),
]
POSTGRES_DROP = [
    f"DROP TRIGGER {APPROVAL}_approval_fits_state ON {APPROVAL}",
    f"DROP TRIGGER {PROPOSAL}_approval_fits_state ON {PROPOSAL}",
    f"DROP FUNCTION {APPROVAL}_fits_state()",
    *(
        statement
        for table in (APPROVAL, LINE, PROPOSAL)
        for statement in (
            f"DROP TRIGGER {table}_frozen ON {table}",
            f"DROP FUNCTION {table}_frozen()",
        )
    ),
]

_ORDER = "tenant_id, run_id, created_by_id, created_at, currency_code"
_PARENT = f"(SELECT state FROM {PROPOSAL} WHERE id = NEW.proposal_id)"  # noqa: S608


def _sqlite(name: str, when: str, table: str, condition: str, message: str) -> str:
    return f"""
        CREATE TRIGGER {table}_frozen_{name} BEFORE {when} ON {table} {condition}
        BEGIN SELECT RAISE(ABORT, '{message}'); END
    """


def _new_and_old(columns: str) -> tuple[str, str]:
    names = columns.split(", ")
    return ", ".join(f"NEW.{n}" for n in names), ", ".join(f"OLD.{n}" for n in names)


_NEW_ORDER, _OLD_ORDER = _new_and_old(_ORDER)
_NEW_CONTENTS, _OLD_CONTENTS = _new_and_old("supplier_id, revision")
SQLITE = [
    _sqlite("order", "UPDATE", PROPOSAL, f"WHEN ({_NEW_ORDER}) IS NOT ({_OLD_ORDER})", FROZEN),
    _sqlite(
        "contents",
        "UPDATE",
        PROPOSAL,
        "WHEN (OLD.state <> 'proposed' OR NEW.state <> 'proposed') "
        f"AND ({_NEW_CONTENTS}) IS NOT ({_OLD_CONTENTS})",
        FROZEN,
    ),
    _sqlite("insert", "INSERT", LINE, f"WHEN {_PARENT} <> 'proposed'", FROZEN),
    _sqlite(
        "update",
        "UPDATE",
        LINE,
        f"WHEN {_PARENT} <> 'proposed' OR OLD.removed_at IS NOT NULL",
        FROZEN,
    ),
    _sqlite(
        "plan",
        "UPDATE OF id, tenant_id, proposal_id, plan_id, item_id, explanation",
        LINE,
        "",
        FROZEN,
    ),
    _sqlite("delete", "DELETE", LINE, "", "a line is never deleted"),
    _sqlite("void", "UPDATE", APPROVAL, "WHEN OLD.voided_at IS NOT NULL", APPROVAL_FROZEN),
    _sqlite(
        "update",
        "UPDATE OF id, tenant_id, proposal_id, content_hash, approved_by_id, approved_at, reason",
        APPROVAL,
        "",
        APPROVAL_FROZEN,
    ),
]
SQLITE_DROP = [
    f"DROP TRIGGER {table}_frozen_{name}"
    for table, names in (
        (PROPOSAL, ("order", "contents")),
        (LINE, ("insert", "update", "plan", "delete")),
        (APPROVAL, ("void", "update")),
    )
    for name in names
]


def create_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    for statement in POSTGRES if schema_editor.connection.vendor == "postgresql" else SQLITE:
        schema_editor.execute(statement)


def drop_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    postgres = schema_editor.connection.vendor == "postgresql"
    for statement in POSTGRES_DROP if postgres else SQLITE_DROP:
        schema_editor.execute(statement)


def rebuilt_on_sqlite(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """The earlier triggers of the tables that SQLite rebuilt. Which ones it rebuilds depends on
    its version and on the direction."""
    if schema_editor.connection.vendor != "sqlite":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        existing = {name for (name,) in cursor.fetchall()}
    for name, create in {
        f"{PROPOSAL}_live_supplier_id_insert": states.parents_on_sqlite,
        f"{states.TRIGGER}_insert": states.create_trigger,
        "proposals_riskcheck_no_change": never_changes_trigger("proposals_riskcheck").code,
    }.items():
        if name not in existing:
            create(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0004_risk_check"),
        ("tenants", "0006_exchange_rate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, rebuilt_on_sqlite),
        migrations.CreateModel(
            name="Approval",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("content_hash", models.CharField(max_length=80)),
                ("approved_at", models.DateTimeField()),
                ("reason", models.TextField(max_length=1000)),
                ("voided_at", models.DateTimeField(editable=False, null=True)),
            ],
            options={
                "ordering": ["id"],
                "abstract": False,
                "base_manager_name": "objects",
            },
        ),
        migrations.CreateModel(
            name="ProposalEdit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("edited_at", models.DateTimeField()),
            ],
            options={
                "ordering": ["id"],
                "abstract": False,
                "base_manager_name": "objects",
            },
        ),
        migrations.RemoveConstraint(
            model_name="riskcheck",
            name="uniq_riskcheck_line_kind",
        ),
        migrations.RemoveConstraint(
            model_name="riskcheck",
            name="uniq_riskcheck_proposal_kind",
        ),
        migrations.AddField(
            model_name="proposal",
            name="replaced_by",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="replaced",
                to="proposals.proposalrun",
            ),
        ),
        migrations.AddField(
            model_name="proposal",
            name="revision",
            field=models.PositiveIntegerField(default=1, editable=False),
        ),
        migrations.AddField(
            model_name="proposal",
            name="state_changed_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="proposalline",
            name="removed_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="riskcheck",
            name="revision",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddConstraint(
            model_name="riskcheck",
            constraint=models.UniqueConstraint(
                condition=models.Q(("line__isnull", False)),
                fields=("tenant", "line", "revision", "kind"),
                name="uniq_riskcheck_line_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="riskcheck",
            constraint=models.UniqueConstraint(
                condition=models.Q(("line__isnull", True)),
                fields=("tenant", "proposal", "revision", "kind"),
                name="uniq_riskcheck_proposal_kind",
            ),
        ),
        migrations.AddField(
            model_name="approval",
            name="approved_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="approval",
            name="proposal",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="approvals",
                to="proposals.proposal",
            ),
        ),
        migrations.AddField(
            model_name="approval",
            name="tenant",
            field=models.ForeignKey(
                editable=False,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="tenants.tenant",
            ),
        ),
        migrations.AddField(
            model_name="approval",
            name="voided_by",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="proposaledit",
            name="edited_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="proposaledit",
            name="proposal",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="edits",
                to="proposals.proposal",
            ),
        ),
        migrations.AddField(
            model_name="proposaledit",
            name="tenant",
            field=models.ForeignKey(
                editable=False,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="tenants.tenant",
            ),
        ),
        migrations.AddConstraint(
            model_name="approval",
            constraint=models.UniqueConstraint(
                condition=models.Q(("voided_at__isnull", True)),
                fields=("tenant", "proposal"),
                name="uniq_approval_not_void",
            ),
        ),
        migrations.AddConstraint(
            model_name="approval",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("voided_at__isnull", True), ("voided_by__isnull", True)),
                    models.Q(("voided_at__isnull", False), ("voided_by__isnull", False)),
                    _connector="OR",
                ),
                name="approval_voided_by_someone",
            ),
        ),
        migrations.AddConstraint(
            model_name="approval",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("content_hash", ""), _negated=True),
                    models.Q(("reason", ""), _negated=True),
                ),
                name="approval_hash_and_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="proposaledit",
            constraint=models.UniqueConstraint(
                fields=("tenant", "proposal", "revision"),
                name="uniq_proposaledit_revision",
            ),
        ),
        migrations.RunPython(rebuilt_on_sqlite, migrations.RunPython.noop),
        migrations.RunPython(create_triggers, drop_triggers),
        never_changes_trigger("proposals_proposaledit"),
    ]
