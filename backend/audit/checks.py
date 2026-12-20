"""NFR-4 guard on the role the application ACTUALLY connects with.

Covers both audit tables: audit_auditevent (tenant events) and audit_platformauditevent
(platform events, S2-17).

`check --deploy` (run it with the application's DATABASE_URL, not the migration
owner's) verifies on Postgres that the connected role cannot UPDATE, DELETE or
TRUNCATE the audit table, that the append-only triggers exist and are enabled, and
that session_replication_role is 'origin' (otherwise ordinary triggers are skipped).

Strictness is settings.AUDIT_REQUIRE_RESTRICTED_ROLE: True makes problems an Error
(audit.E001); False downgrades them to a loud Warning (audit.W001), the named
single-role interim. The setting defaults to True whenever DJANGO_DEBUG is off.
On SQLite (local only) only trigger existence is checked.

Note: `migrate` also runs system checks (not deploy ones) so this check never blocks
the owner role's migrate step.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import CheckMessage, Error, Warning, register
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.base.base import BaseDatabaseWrapper

PRIVILEGES = ("UPDATE", "DELETE", "TRUNCATE")


@dataclass(frozen=True)
class ProtectedTable:
    table: str
    postgres_triggers: frozenset[str]
    sqlite_triggers: frozenset[str]


AUDIT_TABLE = ProtectedTable(
    "audit_auditevent",
    frozenset({"audit_auditevent_no_update_delete", "audit_auditevent_no_truncate"}),
    frozenset(
        {"audit_auditevent_no_update", "audit_auditevent_no_delete", "audit_auditevent_no_replace"}
    ),
)
PLATFORM_TABLE = ProtectedTable(
    "audit_platformauditevent",
    frozenset(
        {"audit_platformauditevent_no_update_delete", "audit_platformauditevent_no_truncate"}
    ),
    frozenset(
        {
            "audit_platformauditevent_no_update",
            "audit_platformauditevent_no_delete",
            "audit_platformauditevent_no_replace",
        }
    ),
)
PROTECTED_TABLES = (AUDIT_TABLE, PLATFORM_TABLE)
# Kept for callers that name the original table.
TABLE = AUDIT_TABLE.table


def find_append_only_problems(connection: BaseDatabaseWrapper) -> list[str]:
    """Problems with the CURRENT role's access to the audit tables. Empty means OK.

    Covers audit_auditevent and audit_platformauditevent. Pure logic over one connection:
    tests run it as different roles via SET ROLE.
    """
    vendor = connection.vendor
    if vendor == "postgresql":
        return _postgres_problems(connection)
    if vendor == "sqlite":
        return _sqlite_problems(connection)
    return [f"unsupported database vendor {vendor!r}: append-only cannot be verified"]


def _postgres_problems(connection: BaseDatabaseWrapper) -> list[str]:
    problems: list[str] = []
    with connection.cursor() as cur:
        for spec in PROTECTED_TABLES:
            problems.extend(_postgres_table_problems(cur, spec))
        cur.execute("SHOW session_replication_role")
        mode = cur.fetchone()
        if mode is not None and mode[0] != "origin":
            problems.append(f"session_replication_role is {mode[0]!r}: triggers are skipped")
    return problems


def _postgres_table_problems(cur: Any, spec: ProtectedTable) -> list[str]:
    table = spec.table
    problems: list[str] = []
    cur.execute("SELECT current_user, to_regclass(%s) IS NOT NULL", [table])
    row = cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT current_user returned no row")
    role, exists = row
    if not exists:
        return [f"table {table} does not exist (migrations not applied?)"]
    for privilege in PRIVILEGES:
        cur.execute("SELECT has_table_privilege(current_user, %s, %s)", [table, privilege])
        granted = cur.fetchone()
        if granted is not None and granted[0]:
            problems.append(f"role {role!r} has {privilege} on {table}")
    cur.execute("SELECT has_any_column_privilege(current_user, %s, 'UPDATE')", [table])
    column_update = cur.fetchone()
    if column_update is not None and column_update[0]:
        problems.append(f"role {role!r} has column-level UPDATE on {table}")
    cur.execute(
        "SELECT tgname, tgenabled FROM pg_trigger "
        "WHERE tgrelid = %s::regclass AND NOT tgisinternal",
        [table],
    )
    found = {name: enabled for name, enabled in cur.fetchall()}
    for name in sorted(spec.postgres_triggers):
        if name not in found:
            problems.append(f"trigger {name} is missing")
        elif found[name] != "O":
            problems.append(f"trigger {name} is not enabled (tgenabled={found[name]!r})")
    return problems


def _sqlite_problems(connection: BaseDatabaseWrapper) -> list[str]:
    problems: list[str] = []
    with connection.cursor() as cur:
        for spec in PROTECTED_TABLES:
            cur.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = %s",
                [spec.table],
            )
            found = {r[0] for r in cur.fetchall()}
            problems.extend(
                f"trigger {name} is missing" for name in sorted(spec.sqlite_triggers - found)
            )
    return problems


def audit_checks(
    *, require_restricted: bool, connection: BaseDatabaseWrapper
) -> list[CheckMessage]:
    problems = find_append_only_problems(connection)
    if not problems:
        return []
    detail = "; ".join(problems)
    if require_restricted:
        return [
            Error(
                f"The audit log is not append-only for this database role (NFR-4): {detail}.",
                hint="Connect the app as a role with only SELECT and INSERT on "
                "audit_auditevent and audit_platformauditevent (see backend/audit/README.md), "
                "or fix the triggers.",
                id="audit.E001",
            )
        ]
    return [
        Warning(
            f"AUDIT_REQUIRE_RESTRICTED_ROLE is off and the audit log is not fully protected: "
            f"{detail}.",
            hint="Single-role interim only. NFR-4 is NOT met until a restricted role is used.",
            id="audit.W001",
        )
    ]


@register(deploy=True)
def check_audit_append_only(
    app_configs: Iterable[AppConfig] | None = None, **kwargs: Any
) -> list[CheckMessage]:
    return audit_checks(
        require_restricted=bool(settings.AUDIT_REQUIRE_RESTRICTED_ROLE),
        connection=connections[DEFAULT_DB_ALIAS],
    )
