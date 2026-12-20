# audit: append-only audit log

Writing events: see the contract in `audit/services.py` (`record_event`). Only
`record_event` can insert an `AuditEvent`: `save()` and `save_base()` refuse unless a
private context gate, opened only by `record_event`, is active. An AST test is the second layer.

## What is and is not met (read this first)

The NFR-4 Done-when line ("the app's database role has no UPDATE or DELETE on the table")
is NOT satisfied by this repository alone. It is met by two things together:

1. the guard in this repo (`audit.E001`, below), which fails `check --deploy` whenever the
   connected role can UPDATE, DELETE or TRUNCATE the table; and
2. a two-role setup created by a human on Railway (owner role for `migrate`, restricted app
   role for web and worker), with the grants run by the human.

Until (2) exists, every environment (CI included, which connects as a superuser) runs with a
privileged role and only the triggers protect the table.

## Layers

1. Python: `save()` on an existing row, `delete()`, and `QuerySet.update/delete/bulk_update/
   bulk_create/update_or_create` raise `AppendOnlyViolation` (also on `all_tenants()`).
   Inserts outside `record_event` raise `AuditWriteForbidden`.
2. Triggers (migration `0002_append_only_triggers`): BEFORE UPDATE/DELETE (and TRUNCATE on
   Postgres) raise, for every role. They stop code and mistakes. A privileged role can still
   defeat them, by any of: `ALTER TABLE ... DISABLE TRIGGER`, `DROP TRIGGER`,
   `CREATE OR REPLACE FUNCTION audit_auditevent_refuse()`, `SET session_replication_role =
   replica` (superuser), dropping or recreating the table, or a raw INSERT (forgery; INSERT is
   allowed by design). SQLite triggers are a dev aid: UPDATE, DELETE, and a BEFORE INSERT
   trigger that refuses an insert onto an existing id (so `INSERT OR REPLACE` cannot replace a
   row; chosen over `PRAGMA recursive_triggers`).
3. Privileges (NFR-4): the application role holds only SELECT and INSERT on
   `audit_auditevent`. Proven in tests by creating such a role and `SET ROLE`-ing to it
   (`test_restricted_role_cannot_update_or_delete`, `test_guard_passes_as_restricted_role_and_
   fails_as_superuser`): these run on Postgres in CI, skipped only on SQLite with a visible reason.

## The guard on the real role: `audit.E001` / `audit.W001`

`python manage.py check --deploy` (deploy checks only; `migrate` does not run it) verifies on
Postgres, for the role in the CURRENT `DATABASE_URL`: no UPDATE, DELETE or TRUNCATE privilege
(`has_table_privilege(current_user, ...)`), both triggers exist with `tgenabled = 'O'`, and
`session_replication_role = origin`.

- `AUDIT_REQUIRE_RESTRICTED_ROLE` (settings; env var of the same name) True: problems are an
  Error `audit.E001`. Default True whenever `DJANGO_DEBUG` is off, False in debug.
- False: the same problems are a Warning `audit.W001`. Setting it to 0 in production is a
  named, human-only opt-out for the single-role interim, and NFR-4 is then not met.
- Run it in the web start command and as a deploy step with the APP role's URL (a note for
  `infra`: `python manage.py check --deploy` before gunicorn; `migrate` uses the owner URL).

## Production grants on Railway (options for the human, not decided here)

Railway provisions one Postgres user that owns the tables and may be a superuser (unconfirmed).
An owner can always grant itself back, so `REVOKE` from the sole role is a speed bump.

- A. Two roles: migration owner (runs `migrate`) and an app role with `GRANT SELECT, INSERT` on
  `audit_auditevent` (plus USAGE on its sequence, `REVOKE ... FROM PUBLIC`) and full DML on the
  other tables. Strongest. Needs a second credential set, separate `DATABASE_URL`s and a setup
  script run by the human. Then `AUDIT_REQUIRE_RESTRICTED_ROLE` stays True.
- B. Single role plus the triggers (shipped). Needs `AUDIT_REQUIRE_RESTRICTED_ROLE=0`.
- C. B now, A before the first real customer.

Human-only: choosing A, B or C, creating the role and credentials, running the grants, and
confirming whether the Railway user is a superuser. Runbook and CI second role: `infra` task.

## Test landmine: transactional tests and flush (solved by S2-14)

The triggers also fire on the teardown flush. `django_db(transaction=True)`, `manage.py flush`
and `sqlflush` issue TRUNCATE (Postgres) or DELETE (SQLite) on every table, so they fail once an
audit row exists. Production code never disables the triggers, and neither does the test helper.

Use the `transactional_audit_db` fixture (`tests/conftest.py`, implemented in `tests/db_reset.py`)
for any test that needs real commits (`on_commit`, Celery, concurrency):

- It runs the test with real autocommit and, in a `finally` block (pass or fail), rebuilds the
  TEST database: drops every table, view, sequence and function in `public`, runs `migrate`
  (which re-creates the triggers through migration 0002) and checks that both triggers exist
  and are enabled (`tgenabled = 'O'`), failing loudly otherwise. If the rebuild fails it aborts
  the whole pytest session, because the rest of the suite would run on a broken schema.
- Inside a test, `reset_test_database()` replaces `flush`.
- It cannot be combined with `django_db`, `db` or `transactional_db` (usage error). It refuses
  to run unless the settings module is exactly `config.settings_test` and the connection's
  database is the very test database Django created for this session (its name is recorded
  right after `django_db_setup`, only if it is derived from the configured name as `test_<name>`; a database that merely starts with `test_`, or any call before
  setup, is refused). A refusal at teardown aborts the session instead of masking the test's
  own failure. Monkeypatching the guard from test code cannot be prevented.
- A run that selects only `transactional_audit_db` tests declares no database to pytest-django, so
  the `django_db_setup` override in `tests/conftest.py` creates the test database itself; the
  fixture raises a usage error if no test database was created (S2-14 review N1).
- Cost: one `migrate` per test (seconds). Keep such tests few; rolled-back `django_db` tests
  stay the default. Each pytest-xdist worker has its own test database, so a reset never touches
  another worker.
- Privilege grants made by a human on the real database are not part of migrations, so a reset
  does not restore them. Tests that need a restricted role create it themselves (and must roll
  it back or drop it: roles are cluster-wide).
- Production code must not import the helper: `tests/test_db_reset.py` scans every file outside
  `tests/` (name, import, alias, string and argument-name checks) and fails on any mention.

## Tamper-evident hash chain (later, not implemented)

Per-tenant `prev_hash`/`hash = SHA-256(prev_hash || canonical row)` computed in `record_event`
under a per-tenant advisory lock, plus a verify command and external anchoring of the latest
hash. It is the only control that detects a privileged actor or a raw-INSERT forgery. Cost:
serialised writes per tenant and a verify job. Decision for the human.
