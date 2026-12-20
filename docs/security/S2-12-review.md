# Security review: S2-12 two-role PostgreSQL setup (PR #13, branch task/S2-12-two-role-postgres)

Reviewer: security agent. Scope: `.github/scripts/db-create-app-role.sql`, `.github/scripts/db-grants.sql`, `docker-compose.yml`, `.github/workflows/backend.yml`, `Makefile`, `docs/runbooks/audit-database-roles.md`, against NFR-4, NFR-5, CLAUDE.md rules 5 and 8, and finding F1 of `docs/security/S1-10-review.md`.

## Verdict: BLOCKED (narrow). Two small fixes in S2-12 (F1, F2), then re-review. Everything else is non-blocking or human-only.

The core control works. The restricted role is genuinely restricted. The blockers are a runbook contradiction that can put the owner credential into the api runtime (F1), and a grants script that silently gives full DML to any audit table someone forgets to list (F2), which I reproduced.

## What I ran (throwaway postgres:16-alpine on port 55440, removed afterwards)

Role created with the PR's SQL, migrations run as owner with the repo code, PR's `db-grants.sql` applied twice (idempotent, rc 0). As `inventory_app`:

| Attempt | Result |
|---|---|
| role attributes | not superuser, no createrole, no bypassrls, 0 memberships, owns 0 objects |
| `check --deploy --fail-level ERROR` with app URL and `AUDIT_REQUIRE_RESTRICTED_ROLE=1` | passes (only unrelated security.W warnings) |
| CREATE TABLE in public, CREATE FUNCTION in public, CREATE SCHEMA, CREATE EXTENSION | denied (PG16: no CREATE on public for PUBLIC) |
| `ALTER TABLE audit_auditevent DISABLE TRIGGER`, DROP TRIGGER, CREATE OR REPLACE FUNCTION audit_auditevent_refuse | denied (not owner / no schema CREATE) |
| `SET session_replication_role = replica`, `SET ROLE inventory` | denied |
| UPDATE, DELETE, TRUNCATE on audit_auditevent | denied (42501) |
| `setval` on the audit sequence | denied (needs UPDATE). `nextval` works: the app can burn ids (gaps only, see F8) |
| GRANT on audit table to itself | no-op with warning |
| CREATE TRIGGER on another table, RLS enable/policy, ALTER/DROP other tables | denied (not owner) |
| COPY ... TO PROGRAM, `lo_import`, `pg_shadow` | denied |
| TEMP tables | allowed (PUBLIC keeps TEMP on the database; harmless to the real tables, see F6) |
| UPDATE on `django_migrations` etc. | allowed (full DML on all non-audit tables by design, see F7) |
| Owner creates `platform_auditevent` and `future_t` after the grants | app gets NO privileges on either (loud failure, not wrong grants). Grants re-run then gives the app full DML on `platform_auditevent` (UPDATE and DELETE succeeded, 0 rows): see F2 |
| `pg_default_acl` | empty: no ALTER DEFAULT PRIVILEGES anywhere |

## Findings

### F1. HIGH, blocks. Runbook puts the owner credential in the api service environment
`docs/runbooks/audit-database-roles.md:41-47`.

- Step 3 says `OWNER_DATABASE_URL` is "for the migrate and grants step only (not on api or worker)". Step 4 then runs migrate and grants as the "Release (pre-deploy) command of the api service" using `$OWNER_DATABASE_URL`. A Railway pre-deploy command reads the variables of the service it belongs to, so following step 4 forces `OWNER_DATABASE_URL` onto the api service, and from there into every api process environment. The two steps contradict each other. Any code execution or env disclosure in the api then yields the owner role, which can disable the triggers, and defeats NFR-4 entirely.
- Compose does this correctly (api and worker only ever get the app URL), so the defect is in the Railway guidance only.

Required fix (infra, runbook): state the actual mechanism and an option that keeps the owner URL out of the long-running api/worker processes, for example a separate one-shot Railway service (same image, own variables, owner URL, runs migrate then grants then exits) that the api deploy depends on; or, if the human accepts the owner URL on the api service, say so explicitly as a named NFR-4 weakening. The runbook must not claim "not on api or worker" while instructing the opposite. Human decision between the two; the runbook must list both.

### F2. MEDIUM, blocks (cheap fix). A forgotten audit table silently gets full DML, and nothing fails
`.github/scripts/db-grants.sql:19-20, 28`, `backend/audit/checks.py:28` (`TABLE` hardcoded).

Reproduced: owner creates `platform_auditevent`, grants script re-run with the default list, `inventory_app` runs UPDATE and DELETE on it successfully. The script exits 0, CI is green, and the deploy check only inspects `audit_auditevent`. S2-17 adds exactly such a table. The runbook relies on a human remembering a hand edit in one file.

Required fix (infra, in S2-12): make the grants script fail loudly. After the append-only step, abort when any table in `public` whose name matches `%audit%` (or `%auditevent%`) is not in `append_only_tables`, with a message naming it, via a `DO $$ ... RAISE EXCEPTION` block or `\gexec`. Also add a backend test (backend-dev, can be S2-17) that parses the `append_only_tables` value from the SQL file and compares it with the set of tables of every model derived from `AuditEvent` or carrying the append-only triggers. Assigned to S2-17 (backend-dev): generalise `checks.py` to iterate the same list (the list must have one source of truth) and verify privileges and both triggers per table, and fail with E001 for each. Until S2-17 lands, the name-based abort is the control.

### F3. LOW, fix in S2-12. Grants are not transactional: transient full DML on the audit table
`.github/scripts/db-grants.sql:28-47`.

Step 2 grants UPDATE and DELETE on every table including the audit table, step 3 revokes them afterwards, with no transaction. On every release, while old app instances are still serving, the app role holds UPDATE and DELETE on the audit table for the length of the script. If the script dies between steps 2 and 3 (ON_ERROR_STOP, lost connection), the app keeps full DML on the audit table until the next run. The triggers still block UPDATE and DELETE for the app role, so this is defence in depth, but it is exactly the privilege NFR-4 forbids.

Required fix: wrap the script body in `BEGIN; ... COMMIT;` (psql `\gexec` works inside a transaction), or grant to the non-append-only tables only (compute the table list with `format` and `\gexec` excluding the append-only list). The second also removes the window entirely.

### F4. MEDIUM, human plus infra. Superuser question is left open with no way to verify
`docs/runbooks/audit-database-roles.md:50-51`, `backend/audit/README.md`.

"Confirm whether the Railway default user is a superuser" gives no command. A superuser owner is acceptable only if its credential never reaches api or worker (F1). The app role must be non-superuser with no inherited memberships. Local and CI owner is a superuser (postgres image `POSTGRES_USER`), which is fine for dev.

Required fix (infra, runbook): add the exact verification the human runs as the app role and records in the deploy log: `SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication FROM pg_roles WHERE rolname = current_user;` (all false), `SELECT count(*) FROM pg_auth_members WHERE member = (SELECT oid FROM pg_roles WHERE rolname = current_user);` (0), and `SELECT has_table_privilege(current_user,'audit_auditevent','UPDATE')` (false). Human: run them on Railway and record the owner role's superuser status. Also advise creating the app role from the owner, never from a role that adds memberships (`pg_write_all_data` would make the check fail, which is correct and loud).

### F5. LOW. Schema and database defaults are not revoked, so the setup depends on PostgreSQL 15 or later
`.github/scripts/db-grants.sql:22-25`.

The script revokes table and sequence privileges from PUBLIC but not `CREATE` on schema public nor `TEMP` and `CONNECT` on the database. On PG16 (tested) the app cannot create objects in public. On PG14 or older (the Railway version is not stated anywhere) PUBLIC has CREATE on public, so the app role could plant functions, operators or tables that the owner (a superuser on Railway) then resolves via the search_path during `migrate`. That is a privilege escalation path from app to owner.

Required fix (infra): add `REVOKE CREATE ON SCHEMA public FROM PUBLIC;` (and, if desired, `REVOKE TEMPORARY ON DATABASE <db> FROM PUBLIC` through `format('%I', current_database())`; grant CONNECT explicitly to the app role first). Runbook: require PostgreSQL 15 or later and state it. Human: confirm the Railway Postgres major version.

### F6. INFO. Temp tables allowed for the app role
PUBLIC keeps TEMP on the database. A temp table named like a real table shadows it inside that session only (pg_temp precedes public in the default search_path); it cannot affect other sessions or the real audit table. No action beyond F5's optional revoke.

### F7. INFO. App role has full DML on `django_migrations`, auth tables and everything else
By design ("full DML on all other tables"). Application-level controls (approval integrity, tenant isolation) rely on code, not on database privileges; that is consistent with the SOW, but note that the database does not protect PO approval state from the app role. Not an S2-12 matter. Consider revoking write on `django_migrations` from the app role later.

### F8. INFO. App role can call `nextval` on the audit sequence
It can burn ids, creating gaps in the audit sequence. `setval` is denied. Do not treat id contiguity as evidence of completeness.

### F9. LOW, fix in S2-12 (infra). CI negative control and positive check are mostly sound but could be tighter
`.github/workflows/backend.yml:57-83` (diff lines).

Checked: the positive step overrides `DATABASE_URL` at step level with the app URL, sets `AUDIT_REQUIRE_RESTRICTED_ROLE: "1"` explicitly (needed because `DJANGO_DEBUG=1` defaults it off), uses no secrets, and `contents: read` only. The negative control cannot pass if the check does not run or the DB is unreachable (the `grep` for `audit.E001` then fails), and a superuser owner always trips the privilege problems, so it is not vacuous in practice. Weaknesses:
- `grep -q audit.E001` matches any E001 reason. Tighten to the privilege text (`grep -q "has UPDATE on audit_auditevent"`), so a missing trigger cannot satisfy it.
- Nothing proves in CI that the app role can still INSERT and SELECT. Add a psql step as the app role: `INSERT` into a harmless non-audit table is not needed; instead assert `has_table_privilege('inventory_app','audit_auditevent','INSERT')` is true and UPDATE, DELETE, TRUNCATE false. This catches a grants script that over-revokes (app broken) as well as under-revokes.
- The existing `pytest` job still runs as the owner; fine, because pytest needs CREATE DATABASE.
- Passwords `inventory_app` and `inventory` are throwaway CI values. Acceptable (rule 8 concerns real secrets), see F10.

### F10. LOW. Dev passwords in the repo (rule 8)
`db-create-app-role.sql:4`, `docker-compose.yml:7,43,54,72`, `backend.yml`. They are clearly labelled throwaway and the production path does not use them (the runbook says "create the role yourself, choose a strong password"). Risk: someone reusing `db-create-app-role.sql` against Railway by copy-paste, giving the production app role the password `inventory_app`. Required fix: add a guard in the SQL file header and in the runbook ("never run this file against Railway; step 1 of the runbook is the only production path"). Optional: publish the dev compose db port only on `127.0.0.1` (`"127.0.0.1:5432:5432"`) because it exposes a superuser with a known password on all host interfaces (pre-existing). The runbook itself holds variable names only: clean.

### F11. LOW. Runbook gaps (infra)
`docs/runbooks/audit-database-roles.md`.
- Release command in step 4.2 hardcodes `<app role name>`; fine, but add that the app role name must equal the role in `DATABASE_URL`, and that the same grants must be re-run after every migrate (already stated) including a failed-deploy retry.
- `check --deploy` runs only at release. Add the web start command check (the README already recommends `check --deploy` before gunicorn) so a later privilege drift fails the service start.
- Rollback: describe how to revoke from a mistakenly over-privileged app role (`REVOKE UPDATE, DELETE, TRUNCATE ON audit_auditevent FROM <app>`), not only "do not promote".
- Step 4 requires psql in the image: open item below.

### F12. INFO. Compose and ordering, checked and acceptable
- api and worker share the `backend-env` anchor with the app URL and `AUDIT_REQUIRE_RESTRICTED_ROLE: "1"`. The owner URL appears only in `migrate` and `db-grants` (psql, a one-shot service with no backend code). No path where api or worker obtain the owner URL, except an operator override as in `make db-check` (intended, `--rm`).
- Ordering is `db` healthy, `migrate`, `db-grants`, then api and worker. The grants step is idempotent (tested twice). If `docker compose` runs on an existing volume the `inventory_app` role does not exist, `db-grants` fails with a role error and api/worker never start: loud, and documented in the compose comment. Add the `down -v` line to `README.md` troubleshooting if not present.
- The new table without grants fails loudly for the app role (reproduced), which is the safe direction. Do NOT add `ALTER DEFAULT PRIVILEGES` for the app role: it would give any new audit table full DML. The explicit re-run after migrate (plus F2's abort) is the right design. Note this in the runbook so nobody "improves" it.

## Gaps listed by the PR: disposition

| Gap | Severity | Owner | Required now? |
|---|---|---|---|
| Railway release command needs psql and the grants script in the image | Medium, deploy-time | infra (Dockerfile change or a separate one-shot service, which also solves F1) | No for S2-12 merge if F1 is fixed in the runbook; must be done before the first Railway deploy |
| Railway owner may be a superuser | Medium | Human to verify with the F4 queries | Human-only |
| `checks.py` hardcodes `TABLE` | Medium | backend-dev in S2-17, with F2 | No for S2-12, yes for S2-17 (S2-17 must not merge without it) |

## Human-only items
1. Decide between a separate one-shot migrate service (recommended) and the owner URL on the api service (F1).
2. Create the Railway app role with a strong password, set `DATABASE_URL` (app) and `OWNER_DATABASE_URL`, never commit them.
3. Confirm Railway PostgreSQL major version (15 or later) and whether the owner is a superuser; run the F4 verification queries and keep the output.
4. Never set `AUDIT_REQUIRE_RESTRICTED_ROLE=0` in production.

## Required before re-review (S2-12)
1. F1 runbook contradiction fixed.
2. F2 grants script aborts on an unlisted audit-like table.
3. F3 transaction (or exclusion of audit tables from the broad grant).
4. F5 `REVOKE CREATE ON SCHEMA public FROM PUBLIC` and a PostgreSQL 15 or later requirement; F4 and F10 runbook text; F9 CI tightening (recommended).
Non-blocking, track: F6 to F8, F11, S2-17 items above.

---

# Re-review (PR head 407f074, against first review head 700e16c)

## Verdict: APPROVED. No blocking findings remain. CI on the PR head is green (backend, engine, frontend all pass).

Re-tested on a throwaway postgres:16-alpine (port 55460, removed afterwards), with the PR head scripts:
- Unlisted `platform_audit_log` table: script aborts at the DO block ("audit table(s) not in append_only_tables"), and because it is one transaction the app role ended with no privileges on `other` or `audit_auditevent` (nothing half-applied).
- After dropping the probe: rc 0. After creating `audit_platformauditevent`: rc 0 and the app role has SELECT and INSERT only (UPDATE, DELETE, TRUNCATE false). App role has no CREATE on schema public.

| Finding | Status | Notes |
|---|---|---|
| F1 owner URL in api/worker | Fixed | Runbook rule (lines 19-26), step 2 "Do NOT set OWNER_DATABASE_URL", owner URL only on a separate one-shot migrate service (step 3). I found no remaining path: no pre-deploy command on api, start command (step 4) uses the app URL only, compose api/worker use the app URL. Residual, human: the one-shot service must really be separate in Railway, and its variables must not be shared (Railway shared variables or a reference variable would reintroduce the owner URL on api). Add that sentence to the runbook as a follow-up (non-blocking). |
| F2 unlisted audit table | Fixed | DO block fail closed, tested above, CI probe step. The check is name based (`%audit%`), so a differently named append-only table is not covered. The `checks.py` generalisation stays assigned to S2-17 and must land before S2-17 merges. |
| F3 transaction | Fixed | Single BEGIN/COMMIT with `\gexec` inside, verified rollback. |
| F4 verification queries | Fixed | Runbook step 5. The superuser fact itself is human-only. |
| F5 CREATE on public | Fixed | `REVOKE CREATE ON SCHEMA public FROM PUBLIC` and from the app role, PG15+ stated. Database-level TEMP/CONNECT unchanged (INFO, F6). |
| F9 CI | Mostly fixed | The new step runs UPDATE, DELETE and TRUNCATE as the app URL and requires `permission denied` (a trigger refusal would not match, so it is not vacuous), plus a SELECT. Remaining, LOW, optional: (a) the probe step passes if the grants script fails for any reason, not only the guard; add `grep -q "not in append_only_tables"` on its output. (b) the owner negative control still greps only `audit\.E001`. (c) no CI assertion that the app role can INSERT. None blocks, because the scripts and the check were verified directly above. |
| F10 | Fixed | Dev-only header in the create-role SQL, db port bound to 127.0.0.1. |
| F11 | Fixed (docs) | Start-time check and rollback and role cut-off steps in the runbook. The start-command check needs a Dockerfile or start command change outside S2-12. |

## Still open, not blocking S2-12

1. S2-17 (backend-dev): `checks.py` iterates the same append-only list and checks privileges and both triggers per table, plus a test that parses the list in `db-grants.sql` against the model tables. Mandatory before S2-17 merges.
2. infra, before the first Railway deploy: image with `psql` and the scripts for the migrate service, and the start-command check.
3. Optional hardening: the three F9 CI tweaks above, and the runbook sentence about not sharing variables across Railway services.

## Human-only
1. Create the separate one-shot migrate service in Railway and keep `OWNER_DATABASE_URL` off api and worker (including shared or referenced variables).
2. Create the Railway app role with a strong password, set `DATABASE_URL`, `OWNER_DATABASE_URL`, `APP_ROLE_NAME`; never commit them.
3. Confirm the Railway PostgreSQL major version is 15 or later and whether the owner is a superuser; run the runbook step 5 queries and record the output.
4. Never set `AUDIT_REQUIRE_RESTRICTED_ROLE=0` in production. Merge decision on PR #13.
