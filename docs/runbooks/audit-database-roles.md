# Runbook: two PostgreSQL roles for the audit log (NFR-4, option A)

Human only. Nothing here is applied by an agent. Variables are listed by NAME only; set the
values yourself in Railway and never commit them.

## Why

The app role must not hold UPDATE, DELETE or TRUNCATE on the audit table. Two roles:

- OWNER: owns the tables, runs `migrate` and the grants script.
- APP: used by api and worker. SELECT and INSERT only on append-only audit tables (plus
  USAGE on their sequence); SELECT, INSERT and UPDATE, but not DELETE, on the eight client tables
  that support can mark deleted (S2-37); full DML on all other tables.

`python manage.py check --deploy` raises `audit.E001` when the connected role can UPDATE,
DELETE or TRUNCATE the audit table (details: `backend/audit/README.md`).

Requires PostgreSQL 15 or newer (the grants script also revokes CREATE on schema public).

## Rule: the owner credential never reaches api or worker

The OWNER connection string exists ONLY on a separate one-shot `migrate` service
(migrate, then grants). It is never a variable of the api service or the worker service,
not even for a release or pre-deploy command. A process that holds the owner credential can
grant itself UPDATE and DELETE, which defeats NFR-4. The local `docker-compose.yml` follows
the same shape: services `migrate` and `db-grants` use the owner, `api` and `worker` use the
app role only.

## Files

- `.github/scripts/db-create-app-role.sql`: creates the app role (dev and CI only; on
  Railway create the role yourself, see below).
- `.github/scripts/db-grants.sql`: idempotent, transactional grants. Run as OWNER after
  every migrate. Takes `-v app_role=<role name>`.
- `.github/scripts/check-client-tables-no-delete.sh`: the CI proof for the client tables. It writes
  test data, so never run it against Railway.

## Adding another append-only table (S2-17 PlatformAuditEvent)

1. Add the table name to the `append_only_tables` list at the top of
   `.github/scripts/db-grants.sql` (comma separated, no spaces).
2. The grants script fails closed: it aborts with a non-zero exit if any table in schema
   `public` whose name contains `audit` is not in that list, so forgetting this step blocks
   the migrate service instead of leaving the table with full DML. CI proves it with a
   probe table.
3. `backend/audit/checks.py` currently verifies only `audit_auditevent`: S2-17 (backend-dev)
   must extend it to the new table.
4. Run the grants again after the migration that creates the table.

## Adding a client table that support can mark deleted (S2-37)

Add the table of every new `SoftDeletableModel` to the `no_delete_tables` list in
`.github/scripts/db-grants.sql`. The script aborts if a table with a `deleted_at` column is missing
from it, and a test compares the list with the models. It also aborts if the app role can still delete
from a listed table, for example through a role it inherits from.

This makes "the app never erases the row of a client record" a database rule. It does not protect the
contents: the app role needs UPDATE, so a raw UPDATE could still overwrite or hide a record without an
audit event. It does not stop the OWNER role either. Erasing data on a legal request would need the OWNER
and a procedure of its own, which does not exist yet.

## Railway steps (at deploy time)

1. In the Postgres service, connect with the existing (owner) credentials and create the
   second role (strong password, never pasted into the repo or tickets):
   `CREATE ROLE <app role> LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD '<password>';`
2. api and worker services, variables:
   - `DATABASE_URL`: connection string for the APP role.
   - `AUDIT_REQUIRE_RESTRICTED_ROLE`: unset or `1`. Never `0` in production.
   - `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `REDIS_URL`, `DJANGO_DEBUG` (unset or `0`).
   - Do NOT set `OWNER_DATABASE_URL` or any owner credential on these services.
3. A separate one-shot `migrate` service (same repo, run on each deploy, before api and
   worker are promoted), variables:
   - `OWNER_DATABASE_URL`: connection string for the OWNER role.
   - `APP_ROLE_NAME`: the name of the app role (a name, not a secret).
   Its command, in order:
   1. `DATABASE_URL="$OWNER_DATABASE_URL" python manage.py migrate --noinput`
   2. `psql "$OWNER_DATABASE_URL" -v ON_ERROR_STOP=1 -v app_role="$APP_ROLE_NAME" -f .github/scripts/db-grants.sql`
   The service image needs `psql` and the scripts. That requires a Dockerfile change that
   is not part of S2-12 (open item in the PR).
4. Check at start, api and worker: run
   `python manage.py check --deploy --fail-level ERROR` with the APP `DATABASE_URL` before
   the server or worker starts (start command, for example
   `python manage.py check --deploy --fail-level ERROR && gunicorn ...`). A failure stops
   the start, so a regression in the role is caught on every restart. Needs a backend or
   Dockerfile start command change outside S2-12.
5. Verify the roles (the human runs these on BOTH roles, and records the result):
   - `SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles WHERE rolname = current_user;`
     APP must be all false. If OWNER is a superuser (Railway default user, unconfirmed)
     that is acceptable, but record it.
   - `SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = current_user;`
     APP must be a member of no role (no inherited owner or admin rights).
   - `SELECT pg_has_role(current_user, '<owner role>', 'USAGE');` as APP must be false.
   - `SELECT has_table_privilege(current_user, 'audit_auditevent', p) FROM unnest(ARRAY['UPDATE','DELETE','TRUNCATE']) p;`
     as APP must return false, false, false.
   - `SELECT c.relname, has_table_privilege(current_user, c.oid, 'DELETE, TRUNCATE') FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid WHERE a.attname = 'deleted_at' AND NOT a.attisdropped AND c.relkind = 'r';`
     as APP must list the eight client tables, each with false (S2-37). `audit.E001` does not check
     these. The grants script does, and aborts if the app role still has either right.
   - The migrate service logs show the grants script finished, the api start logs show no
     `audit.E001`.

## Rollback

- If the check fails at start or in the migrate service, do not promote the release.
  Redeploy the previous image (never one older than S2-22 while deleted
  records exist: see `support-deletion.md`).
- If the grants were applied wrongly, as OWNER revoke at once:
  `REVOKE UPDATE, DELETE, TRUNCATE ON audit_auditevent FROM <app role>;` (repeat for every
  append-only table) and `REVOKE DELETE, TRUNCATE ON <table> FROM <app role>;` for each client
  table in `no_delete_tables`, then re-run the CURRENT grants script.
- If the `migrate` service itself goes back to a version older than S2-37, its older grants script
  gives DELETE on the client tables back. Run the current `db-grants.sql` as OWNER again right after,
  and repeat the client-table query of step 5.
- To cut the app role off entirely: `REVOKE ALL ON ALL TABLES IN SCHEMA public FROM <app role>;`
  and `ALTER ROLE <app role> NOLOGIN;`, then rotate its password.
- Never set `AUDIT_REQUIRE_RESTRICTED_ROLE=0` to get past a failure without recording the
  NFR-4 exception.

## Local and CI

- `docker compose up --build`: `migrate` (owner), then `db-grants`, then api and worker as
  the app role. The db port is bound to 127.0.0.1 only. `make db-check` proves the check
  passes as app and fails as owner.
- CI (`backend.yml`): same sequence, plus negative controls: the check fails as owner with
  `audit.E001`; the app role gets `permission denied` on UPDATE, DELETE and TRUNCATE; the
  grants script aborts when an unlisted `*audit*` table exists. For the client tables,
  `check-client-tables-no-delete.sh` proves that the app role cannot DELETE or TRUNCATE them and that
  the support deletion and restore still work.
- Changing the app role name means changing it in compose, CI and the script call.
