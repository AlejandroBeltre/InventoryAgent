"""The database checks that a decision and its record agree, also when something writes raw SQL.

1. A record of a decision belongs to the tenant of its proposal.
2. An approval names the current revision of the proposal, and a risk severity that is not lower
   than that of the stored checks of that revision. Without any check it is high risk (FR-E3).
   Whether every kind of check is there is for the application to see (risk.with_risk): the kinds
   change with it. Rows from before migration 0010 have no revision and stay as they are.
3. A proposal is rejected exactly while it has a rejection, and has a cancellation only when it is
   cancelled. Checked when the transaction ends, because two rows change one after the other.

SQLite (local tests only) has no triggers at the end of a transaction, so it does not have the last
one, as in migration 0006.
"""

from typing import Any

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

PROPOSAL = "proposals_proposal"
APPROVAL = "proposals_approval"
REJECTION = "proposals_rejection"
CANCELLATION = "proposals_cancellation"
FITS_STATE = "proposals_decision_fits_state"

OTHER_TENANT = "a decision belongs to the tenant of its proposal"
OTHER_REVISION = "an approval names the current revision of its proposal"
LOWER_RISK = "an approval has at least the severity of the risk checks"
UNRECORDED = "a proposal is rejected exactly while it has a rejection"
NOT_CANCELLED = "only a cancelled proposal has a cancellation"

_CHECKS = (
    "SELECT 1 FROM proposals_riskcheck "
    "WHERE proposal_id = NEW.proposal_id AND revision = NEW.revision"
)
# An edit that is under way finishes first, and its new revision is then the current one.
LOCK = " FOR SHARE"
# (table, name of the trigger, what is refused, message)
RULES = [
    *(
        (
            table,
            f"{table}_tenant",
            f"NEW.tenant_id <> (SELECT tenant_id FROM {PROPOSAL} WHERE id = NEW.proposal_id)",  # noqa: S608
            OTHER_TENANT,
        )
        for table in (APPROVAL, REJECTION, CANCELLATION)
    ),
    (
        APPROVAL,
        f"{APPROVAL}_revision",
        "NEW.revision IS NULL OR NEW.revision <> "  # noqa: S608
        f"(SELECT revision FROM {PROPOSAL} WHERE id = NEW.proposal_id{LOCK})",
        OTHER_REVISION,
    ),
    (
        APPROVAL,
        f"{APPROVAL}_severity",
        # Without a revision the rule above refuses it.
        f"""NEW.revision IS NOT NULL AND COALESCE(NEW.risk_severity, '') <> 'HIGH' AND (
            NOT EXISTS ({_CHECKS})
            OR EXISTS ({_CHECKS} AND severity = 'HIGH')
            OR (NEW.risk_severity IS NULL AND EXISTS ({_CHECKS} AND severity IS NOT NULL))
        )""",
        LOWER_RISK,
    ),
]


def create_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    postgres = schema_editor.connection.vendor == "postgresql"
    # After the insert, so that the constraints of the row itself answer first.
    for table, name, refused, message in RULES:
        if postgres:
            schema_editor.execute(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF {refused} THEN
                        RAISE EXCEPTION '{message}' USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NULL;
                END;
                $$
            """)
            schema_editor.execute(f"""
                CREATE TRIGGER {name} AFTER INSERT ON {table}
                FOR EACH ROW EXECUTE FUNCTION {name}()
            """)
        else:
            schema_editor.execute(f"""
                CREATE TRIGGER {name} AFTER INSERT ON {table} WHEN {refused.replace(LOCK, "")}
                BEGIN SELECT RAISE(ABORT, '{message}'); END
            """)
    if not postgres:
        return
    schema_editor.execute(f"""
        CREATE FUNCTION {FITS_STATE}() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            proposal bigint;
            now_in text;
        BEGIN
            IF TG_TABLE_NAME = '{PROPOSAL}' THEN
                proposal := NEW.id;
            ELSE
                proposal := NEW.proposal_id;
            END IF;
            SELECT state INTO now_in FROM {PROPOSAL} WHERE id = proposal;
            IF (now_in = 'rejected') IS DISTINCT FROM
                    EXISTS (SELECT 1 FROM {REJECTION} WHERE proposal_id = proposal) THEN
                RAISE EXCEPTION '{UNRECORDED}' USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF now_in <> 'cancelled'
                    AND EXISTS (SELECT 1 FROM {CANCELLATION} WHERE proposal_id = proposal) THEN
                RAISE EXCEPTION '{NOT_CANCELLED}' USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NULL;
        END;
        $$
    """)  # noqa: S608
    for table in (PROPOSAL, REJECTION, CANCELLATION):
        schema_editor.execute(f"""
            CREATE CONSTRAINT TRIGGER {table}_decision_fits_state AFTER INSERT OR UPDATE ON {table}
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION {FITS_STATE}()
        """)


def drop_triggers(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    postgres = schema_editor.connection.vendor == "postgresql"
    for table, name, _refused, _message in RULES:
        if postgres:
            schema_editor.execute(f"DROP TRIGGER {name} ON {table}")
            schema_editor.execute(f"DROP FUNCTION {name}()")
        else:
            schema_editor.execute(f"DROP TRIGGER {name}")
    if postgres:
        for table in (PROPOSAL, REJECTION, CANCELLATION):
            schema_editor.execute(f"DROP TRIGGER {table}_decision_fits_state ON {table}")
        schema_editor.execute(f"DROP FUNCTION {FITS_STATE}()")


class Migration(migrations.Migration):
    dependencies = [("proposals", "0010_justification")]

    operations = [migrations.RunPython(create_triggers, drop_triggers)]
