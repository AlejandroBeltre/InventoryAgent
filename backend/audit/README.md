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

## Test landmine: transactional tests and flush

The triggers also fire on the teardown flush. `django_db(transaction=True)`, `manage.py flush`
and `sqlflush` issue TRUNCATE (Postgres) or DELETE (SQLite) on every table, so any such test
fails at teardown once an audit row exists. Production code must never disable the triggers. A
task that needs transactional tests (Celery, `on_commit`, concurrency) must first add a
test-only database fixture that recreates the test database instead of flushing it (open
`backend-dev` task; see the note in `tests/conftest.py`). Existing tests use rolled-back
`django_db` tests and patch the atomic check.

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

`PlatformAuditEvent.objects` (the default manager) refuses every read with
`PlatformAuditReadForbidden`: iteration, `count`, `exists`, `get`, `first`, `values`, `aggregate`,
`iterator`, `raw`, and so on, also on chained querysets. The one path is
`PlatformAuditEvent.objects.read_as_platform_operator(operator=user)`, which also refuses while a
tenant context is active and unless `operator` is a saved, active user. It does NOT decide who is a
platform operator (open decision, below).

Residual risks, stated plainly:

* Django's own base manager (`internal_reads`, used by the user-deletion PROTECT check and
  `refresh_from_db`) can read, otherwise `user.delete()` would raise the wrong error. Anything holding
  the model class could use it.
* A queryset obtained outside a tenant context keeps working if carried into one.
* Both are closed by the AST tests, not at runtime: no production file outside `audit/` (other than
  the label string in `config/settings.py`) may name the model, its managers, the reader or the write
  gate (`tests/test_platform_audit.py`), and the construction ban covers the model too. A view or
  serializer cannot expose the log without naming it. The tests are tripwires for static forms.
  Callers use only `record_platform_event`.
* The model is listed in `TENANT_EXEMPT_MODELS` (it has no tenant), so `tenants.E004` is satisfied.

### Grants for the app role (for S2-12 / the human)

Run as the migration owner, after `migrate`, with `<app_role>` the application's role:

    GRANT SELECT, INSERT ON audit_platformauditevent TO <app_role>;
    GRANT USAGE ON SEQUENCE audit_platformauditevent_id_seq TO <app_role>;
    REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON audit_platformauditevent FROM <app_role>;
    REVOKE ALL ON audit_platformauditevent FROM PUBLIC;
    -- no column-level UPDATE either; verify: python manage.py check --deploy (as the app role)

SELECT is needed because the insert uses `RETURNING id` and the platform read path. The existing
`audit_auditevent` grants are unchanged.

### Open decisions (options, not chosen)

1. Who may read the platform log, and where the read surface lives: (a) no API, a management command
   run by the human with the owner role; (b) a staff-only endpoint under a separate permission class
   (the repo bans `is_staff`/`is_superuser` reads and `IsAdminUser`, so a new explicit operator role
   or allowlist would have to be defined); (c) read directly in the database with a read-only role.
2. Whether reading the platform log is itself audited (a platform event per read).
3. Whether the platform log gets the same later hash chain as the tenant log.
4. Retention and erasure: like F9, users who appear as actors can never be deleted.
