# Security review S2-15: membership writes enforced in the database

PR #15, branch task/S2-15-membership-db-enforcement (commit 44ac058). Reviewer: security agent.
Rules in scope: CLAUDE.md 1, 2, 5. Origin: S1-12 review gates G1 and R5.

## Verdict: APPROVED (no blocking findings). Two low and two informational items, none gate the merge.

Method: read the diff, then ran it. PostgreSQL 16 throwaway container (port 55442, removed), migrations applied, a separate login role `app` with only SELECT/INSERT/UPDATE/DELETE on ordinary tables (the S2-12 shape). The four membership test files (230 tests) pass on PostgreSQL.

## What was attacked, and result (PostgreSQL, role `app`, rows present)

| Route | Result |
|---|---|
| Plain UPDATE / DELETE / INSERT | Refused by trigger |
| Session-level `set_config(name, '1', false)` then UPDATE | Refused (value is not txid) |
| CTE write (`WITH x AS (UPDATE ... RETURNING)`) | Refused |
| `INSERT ... ON CONFLICT DO UPDATE` | Refused (BEFORE INSERT fires) |
| `COPY ... FROM` | Refused (row triggers fire) |
| TRUNCATE | Permission denied for `app` (S2-12 grants), not blocked by trigger |
| `ALTER TABLE ... DISABLE TRIGGER`, RENAME, CREATE RULE | "must be owner" |
| `SET session_replication_role = replica` | Permission denied (superuser only) |
| `CREATE OR REPLACE FUNCTION`, CREATE TABLE ... INHERITS | Permission denied for schema public |
| Savepoint paths: SET LOCAL in savepoint then `ROLLBACK TO` an earlier one | Flag undone, write refused |
| SET LOCAL in savepoint then RELEASE | Flag survives to the end of the transaction (expected; inside service_writes it is cleared on normal exit) |
| Views, partitions: no such objects; any would need DDL | n/a |
| Tenant delete cascade | Blocked by FK first, and would hit the trigger: fail closed |
| Hostile SQL that knows the name: `BEGIN; select set_config('app.membership_service_write', txid_current()::text, true); UPDATE ... role='approver', can_approve_risky=true; COMMIT` | SUCCEEDS |

Conclusions:
- Txid binding is sound against anything that does not know the setting: a stale value, a session-level SET, a value from an earlier or pooled transaction, or another connection (SET LOCAL is per transaction; a second connection has its own value). It is not a secret: `txid_current()` is callable by any role, so a holder of arbitrary SQL defeats it with one statement. The code and migration docstrings say exactly this ("not a malicious holder of a database connection"). This is honest and acceptable for the stated goal (Done-when targets plain QuerySet, raw SQL that does not know the flag, ContentType, Manager). The residual risk stays: SQL injection or a compromised app credential can still change `can_approve_risky`. The CHECK constraint `elevated_only_approver` still limits the shape of the result.
- Python-side: ContextVar depth means a copied context in another thread (sync_to_async with thread_sensitive=False) passes the Python guard but has no flag on its own connection, so the DB refuses. Fail closed. Connections are per thread, so threads cannot share the flag.
- Exception path: the clear is skipped on exception and `needs_rollback`, and atomic rollback restores the GUC (verified, including to an earlier savepoint). Autocommit is not a problem because service_writes always opens atomic. ATOMIC_REQUESTS is not a problem: the flag is cleared at depth-0 normal exit even inside an outer transaction, so later statements in the same request are refused (test `test_flag_does_not_cover_statements_after_the_block`).
- Body of service_writes is trusted: any SQL run inside the block (depth 0 to exit) is allowed on membership. The only callers are services.py (lines 195, 216, 320), tests, and `tests/membership_helpers.py` (test code only; not imported by production, verified by grep). No production back door found. Bootstrap goes through services (line 320).
- 0005 immutability trigger is kept; the builder's change to `test_db_trigger_blocks_tenant_and_user_change_in_raw_sql` (run inside service_writes) is legitimate: it isolates the 0005 trigger, and the new tests cover refusal without the flag. Not a weakening.
- `accounts/_write_guard.py` added to the `.cursor()` allowlist: acceptable. Only fixed statements, constant table and setting names, no tenant rows. Residual: the allowlist is by path, so future edits to that file are not re-flagged; keep it small.
- Migration 0006: vendor-checked (raises on other vendors), reversible, no backfill, brief lock at CREATE TRIGGER. Row trigger cost is one plpgsql call and one `txid_current()` per written row on a low-volume table; no concern. Flush for tests is handled by the existing conftest (TRUNCATE not blocked on PostgreSQL).

## Findings

### L1 (Low): R5 ban names without a snippet
File: backend/tests/test_membership_ban.py, `_BANNED_CALL_NAMES` lines ~129 and ~138 (`get_for_models`, `itemgetter`) have no entry in `EVASIONS` (the other 17 new names and the 7 new modules each have one). Required fix: add one snippet each (for example `ContentType.objects.get_for_models(a, b)` and `from operator import itemgetter\nitemgetter(0)(x)`; note the second is already caught by the `operator` module ban, so use a call form that does not import). Not blocking.

### L2 (Low): SQLite flag is forgeable by any statement on the connection
File: backend/accounts/migrations/0006_membership_service_write_triggers.py (SQLITE_FORWARD) and `_write_guard.py` `_set_db_flag`. A one-row ordinary table; `INSERT INTO accounts_membership_write_flag` on the same connection satisfies the trigger. Judged acceptable: SQLite is local tests only, Postgres is the production and CI target, and both docstrings say so. Required: keep a CI check or `check --deploy` guard that production never runs on SQLite (an existing deploy check may cover this; confirm in S2-12 follow-up). Not blocking.

### I1 (Info): TRUNCATE is not trigger-blocked
Protection relies on the role not holding TRUNCATE (verified denied for `app`). A table-owner or single-role deploy (S2-12 option B or C) holds it. Human-only: run the S2-12 two-role grants on Railway. Optional hardening for a later task: add a `BEFORE TRUNCATE` statement trigger the way audit 0002 does, with the test flush using an exemption such as a role check, or leave documented.

### I2 (Info): only the `default` DB alias, and rebuild caveat
Triggers exist only on the default database; a second alias or a SQLite table rebuild of `accounts_membership` drops them. Documented in the migration. Later migrations that remake the table must recreate the triggers; a `check --deploy` assertion that both triggers exist (as audit/checks.py does for audit) would make this loud. Assign to a later task (suggest extending S2-12 deploy checks).

## Human-only
- Run the two-role grants on Railway (no TRUNCATE, no DDL for the app role); without it the DB layer here is a speed bump for anyone with the app credential.
- Accept the residual: arbitrary-SQL holders can set the flag (documented).
- Merge of this Security-critical PR after line-by-line read.

## Assigned to later tasks
- L1 snippets: backend-dev, can ride along on the next membership or R5 PR.
- I1/I2: a deploy check (`check --deploy`) asserting the membership triggers exist and enabled and the app role lacks TRUNCATE on accounts_membership: backend-dev, with S2-12 follow-up.
- pgbouncer transaction pooling was reasoned, not tested by the builder; I agree with the reasoning (the flag is transaction-local and txid-bound) but did not test either. Verify on the Railway deploy.
