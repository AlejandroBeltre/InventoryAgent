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

## Platform audit log: events with no tenant (S2-17)

Owner decision 2026-12-20: events that belong to no tenant live in a second append-only table in
the same database, `audit_platformauditevent` (model `PlatformAuditEvent`). Examples: tenant
creation, password changes, superuser/staff flag changes, login of a user with no membership,
bootstrap events, anything outside a tenant context. Events inside a tenant keep using
`record_event`. Not wired into any caller yet (no endpoints exist); this section is the contract.

### Writing: `record_platform_event`

    record_platform_event(*, event_type, actor, target=None, payload=None, correlation_id=None)

Same conventions as `record_event`: keyword-only; inside the same `transaction.atomic()` as the
mutation (`AuditNotInTransaction`); `event_type` dotted lowercase; `actor` a saved user or None;
JSON-safe payload; correlation id 1-64 of `[A-Za-z0-9._:-]` (defaults to `correlation_scope`);
every problem raises `InvalidAuditEvent`, nothing is swallowed. Differences: no tenant is
needed or recorded (it may still be called inside a tenant context, for example a password change
in a tenant request); `target` is any saved model instance (no tenant comparison); payload keys that
look like secrets (password, token, secret, api_key, otp, authorization, ...) are refused, at any
depth. That key list is a tripwire, not proof.

### Protection layers (same three as AuditEvent)

1. Python: `save()` on an existing row, `delete()`, queryset `update/delete/bulk_update/bulk_create/
   update_or_create/_raw_delete` refuse. Inserts need a private context gate opened only by
   `record_platform_event` (separate from the tenant gate: opening one does not open the other).
2. Triggers (migration `0004_platform_append_only_triggers`): BEFORE UPDATE/DELETE and (Postgres)
   TRUNCATE raise; SQLite also gets the `INSERT OR REPLACE` guard. Same bypasses as in the layer 2
   list above for a privileged role.
3. Privileges: the app role holds only SELECT and INSERT. `check --deploy` (`audit.E001`/`W001`) now
   covers both tables: table-level and column-level UPDATE/DELETE/TRUNCATE, triggers present and
   enabled.

### Reading: there is no tenant to scope by, so reads are refused by default

`PlatformAuditEvent.objects` (the default manager) refuses READS with `PlatformAuditReadForbidden`.
Two runtime guards, not "every possible read form":

* Materialisation: iteration, `count`, `exists`, `get`, `first`, `values`, `aggregate`, `iterator`,
  `explain`, `contains`, `raw`, also on chained querysets.
* Embedding in another query (`Exists`, `Subquery`, `field__in=qs`, `OuterRef` forms) and set
  combinators (`union`, `intersection`, `difference`): the queryset's SQL query class refuses to compile
  into an outer query or to hand out a compiler (S2-17 security review, F1 and R1).

The one read path is `PlatformAuditEvent.objects.read_as_platform_operator(operator=user)`, which also
refuses while a tenant context is active and unless `operator` is a saved, active user. It does NOT
decide who is a platform operator (decision below); treat it as a seam, not authorisation.

Not covered at runtime, only by the AST bans below: raw SQL, Django's own base manager
(`internal_reads`, used by the user-deletion PROTECT check and `refresh_from_db`, which can read and be
used in subqueries), historic models in migrations, `loaddata`/`deserialize` (these can also insert,
as for the tenant log), and a queryset obtained outside a tenant context and carried into one. The
AST tests: no production file outside `audit/` may name the model, its managers, the reader or the
write gate; the only exception is the single literal `"audit.PlatformAuditEvent"` in
`config/settings.py` (`TENANT_EXEMPT_MODELS`), blanked before scanning with the file otherwise fully
scanned, and pinned to occur once. Callers use only `record_platform_event`. They are tripwires for
static forms; dynamic access (a generic endpoint taking a model label from a request) must be rejected
in review. Nothing may catch and render `ProtectedError` from a user deletion: it carries whole
platform rows.

### Payload rules and the caller requirement

`event_type` and correlation ids are matched with `fullmatch` (a trailing newline is refused), in both
`record_event` and `record_platform_event`. Both functions cap the payload at 16 KB of JSON and 8
levels of nesting (`InvalidAuditEvent`, never a raw `RecursionError`).

`record_platform_event` additionally runs a secrets TRIPWIRE: keys are normalised (NFKC, case-folded,
separators dropped; non-ASCII keys are refused), matched against a list of secret-like names, and
string values are checked for secret shapes (bearer/basic credentials, JWTs, private-key headers, URLs
with credentials, long hex or base64 blobs, JSON strings holding secret keys). The refusal never echoes
the value. It is a denylist: it will miss secrets under innocent names, and the log is irreversible
(the app role cannot delete, backups keep everything).

Design note (review R3): the 16 KB cap also applies to the tenant log, so a batch event that lists more
than roughly 1,500 ids fails loudly. The import tasks must design around it (record counts, a range and a
content hash for large batches) or the human sets a separate cap for the tenant log.

DONE in S2-01 (see "Payload allowlist" below). The requirement, kept for the record: a per-`event_type` payload allowlist (registry `event_type -> permitted keys`; unregistered
types or unlisted keys are refused), values built server-side, never a request body or `snapshot(user)`,
ids rather than personal data (payloads can never be erased), and `actor`, `target` and `event_type`
never request-supplied.

### Grants for the app role (for S2-12 / the human)

Run as the migration owner, after `migrate`, with `<app_role>` the application's role:

    GRANT SELECT, INSERT ON audit_platformauditevent TO <app_role>;
    GRANT USAGE ON SEQUENCE audit_platformauditevent_id_seq TO <app_role>;
    REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON audit_platformauditevent FROM <app_role>;
    REVOKE ALL ON audit_platformauditevent FROM PUBLIC;
    -- no column-level UPDATE either; verify: python manage.py check --deploy (as the app role)

SELECT is needed because the insert uses `RETURNING id` and the platform read path. The existing
`audit_auditevent` grants are unchanged.

### Open decisions (options; the recommendation is the security reviewer's, the human decides)

1. Who may read the platform log and where. RECOMMENDED for the MVP (not implemented): a management
   command inside `audit/` (the only package allowed to name the model), run by the human, with no HTTP
   surface; a read-only database role for ad hoc inspection; the staff endpoint deferred until a real
   operator role exists (its own Security-critical task: explicit role, MFA, not `is_staff`, which the
   repo bans reading); and each read of the audited path recorded as a `platform_audit.read` platform
   event (filters, row count, operator) in the same transaction. A read-only DB role cannot write that
   event, so it is for inspection only. `read_as_platform_operator` should then take the command's own
   gate instead of a user object.
2. Whether the platform log gets the later hash chain (the only control that detects raw-INSERT forgery
   or a privileged role).
3. Retention and erasure: users who appear as actors can never be deleted (PROTECT), payload personal
   data can never be erased.


## Reading the tenant log: the CSV export (S6-05)

`GET /api/audit-events/csv/` (`audit/export.py`) gives an administrator every event of their own
tenant, oldest first. It is complete before the first byte is sent: a failure is an error, never a
shorter file. Platform events are not in it. An event without an actor reads "System or not signed
in", except one with `declared_operator` in its payload (support deletions), which reads "Support"
and has the declared name in a column of its own, marked as not verified. Texts that a spreadsheet
could run as a formula are defused: with an apostrophe in plain cells, and with a JSON escape in the
payload, which still parses to the same value.

A new payload key called `declared_operator` would change who an event is shown as: only
`support/services.py` may write it. `tests/test_audit_export.py` runs the full flow (import to
ordered) and fails if a step is missing from the file: extend it with each new step of the flow.

## Payload allowlist (S2-01, the hard gate for the first caller)

`audit/payloads.py` holds `PAYLOAD_KEYS`: event type -> the EXACT set of payload keys. `record_platform_event`
calls `payloads.enforce` before anything else is checked and refuses an event type that is not listed,
a payload with an extra or a missing key, and any value that is not a plain scalar (str, int, bool, None).
The secrets tripwire then still runs on top. The authentication code applies the same table to its
tenant events (`accounts.audit_events.emit`).

Adding an event type is a security-reviewed change to that one literal. Rules: ids, counts, booleans and
short fixed vocabularies only; never a password, token, key, email, name or request-supplied text; who
the event is about goes in `target`, who did it in `actor`. Failed logins for an unknown email store no
email and no hash (the S2-01 choice; a keyed hash would need a documented key and rotation).

`UNRESTRICTED_EVENT_TYPES` must stay empty. Tests that exercise the log's own mechanics with throwaway
types patch it inside the test (see tests/test_platform_audit.py); a test pins it empty in production
code and bans assigning it there.
