# Runbook: two PostgreSQL roles for the audit log (NFR-4, option A)

Human only. Nothing here is applied by an agent. Variables are listed by NAME only; set the
values yourself in Railway and never commit them.

## Why

The app role must not hold UPDATE, DELETE or TRUNCATE on the audit table. Two roles:

- OWNER: owns the tables, runs `migrate` and the grants script.
- APP: used by api and worker. SELECT and INSERT only on append-only audit tables (plus
  USAGE on their sequence); full DML on all other tables.

`python manage.py check --deploy` raises `audit.E001` when the connected role can UPDATE,
DELETE or TRUNCATE the audit table (details: `backend/audit/README.md`).

## Files

- `.github/scripts/db-create-app-role.sql`: creates the app role (local dev password; on
  Railway create the role yourself, see below).
- `.github/scripts/db-grants.sql`: idempotent grants. Run as OWNER after every migrate.
  Takes `-v app_role=<role name>`.

## Adding another append-only table (S2-17 PlatformAuditEvent)

Edit the `append_only_tables` list at the top of `.github/scripts/db-grants.sql` (comma
separated table names, for example `audit_auditevent,<platform audit table name>`). Tables
not in the list get full DML. Run the script again after the migration that creates the
table. The deploy check in `backend/audit/checks.py` currently verifies only
`audit_auditevent`: extending it is a request for backend-dev.

## Railway steps (at deploy time)

1. In the Postgres service, connect with the existing (owner) credentials and create the
   second role (choose a strong password, do not paste it into the repo or tickets):
   `CREATE ROLE <app role> LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '<password>';`
2. Variables on the api and worker services:
   - `DATABASE_URL`: connection string for the APP role.
   - `AUDIT_REQUIRE_RESTRICTED_ROLE`: leave unset or `1`. Never `0` in production.
   - `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `REDIS_URL`: as already documented.
3. Variable for the migrate and grants step only (not on api or worker):
   - `OWNER_DATABASE_URL`: connection string for the OWNER role.
4. Release (pre-deploy) command of the api service, in this order:
   1. `DATABASE_URL="$OWNER_DATABASE_URL" python manage.py migrate --noinput`
   2. `psql "$OWNER_DATABASE_URL" -v ON_ERROR_STOP=1 -v app_role=<app role name> -f .github/scripts/db-grants.sql`
   3. `python manage.py check --deploy --fail-level ERROR` (runs with the APP `DATABASE_URL`;
      a failure blocks the release)
   The image must contain `psql` and the scripts: this needs a Dockerfile change that is
   not part of S2-12 (see the PR, open item).
5. Verify: the release logs show no `audit.E001`. Confirm whether the Railway default user
   is a superuser; if the OWNER is a superuser that is acceptable, the APP role must not be.
6. Rollback: if the check fails, do not promote the release. Never set
   `AUDIT_REQUIRE_RESTRICTED_ROLE=0` to get past it without recording the NFR-4 exception.

## Local and CI

- `docker compose up --build`: `migrate` (owner) then `db-grants`, then api and worker run
  as the app role. `make db-check` proves the check passes as app and fails as owner.
- CI (`backend.yml`): same sequence, plus a negative control that must fail as owner.
  Changing the app role name means changing it in compose, CI and the script call.
