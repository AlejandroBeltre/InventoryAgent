# S2-10 security review: synthetic demo data generator

- Task: S2-10 (Standard), FR-C3. Reviewed because it adds an entry to `backend/audit/payloads.py`.
- Branch: `claude/project-thread-4orbvb`, head `cdb812f`, diff `b33d2d9..cdb812f`. The import engine below it is covered by `S2-05-review.md` and was not reviewed again. Reviewed 2026-12-26. Reviewer: security agent.
- Checks I ran, in a copy outside the repository on a throwaway PostgreSQL 16:
  - `test_demo_data`, `test_platform_audit` and `test_import_jobs`: 213 passed, 3 skipped. The audit, tenant scoping, harness and bootstrap tests, and the 41 engine generator tests, also pass.
  - The command itself, connected as the restricted `inventory_app` role with the grants of `db-grants.sql`.
- Not run to the end: the full backend suite (stopped at my time limit). CI must be green before merge.

## Verdict: APPROVED (not blocked)

No code path of the command can change an existing tenant. There are two Low findings. F1 is a gap against CLAUDE.md rule 5 and should be fixed in this PR; it is not exploitable. F2 is hardening.

## What was checked

| Point | Result |
|---|---|
| Existing tenants | Safe. An existing slug is refused before anything is written. If two runs race, the unique slug refuses one and its transaction rolls back. A hash over every row of the first demo tenant (records and audit events) was the same after creating a second tenant and after a refused run with the first one's slug. |
| Tenant scoping | All reads and writes run inside `tenant_context(tenant)` through the scoped manager. `bulk_create` refuses rows and foreign keys of another tenant. No `all_tenants()`, no raw SQL. |
| Endpoints | None added, so the cross-tenant harness needs no entry. |
| Audit of loaded rows | Complete. For each entity the rows in the `demo.rows_created` events equal the stored rows (15,739 for the food tenant). The largest payload was 15,901 bytes, under the 16 KB limit. |
| Null actor | Correct: an operator command has no user, as in the other operator commands. The `demo.` event type keeps these rows apart from a person's import. |
| `tenant.created` payload entry | Approved. The payload is exactly `{}`, the target is the tenant id, and actor, target and type are set by the server. It meets the condition of `S2-17-review.md`. |
| Transaction and rollback | Creation, load, audit events and file writing share one outer transaction. A refused row or a failed write left no tenant, row or event. |
| Loud failure | A refused row raises `DemoRejected` with file, row and column. Bad arguments and write errors are command errors. Nothing is swallowed. |
| File writing | Only into a new or empty folder, with fixed file names. No tenant data is written, only generated data. The operator chooses the path; no request can reach it. `backend/demo-data/` is ignored by git. |
| `audit_batches` made public | A rename only. It reads and writes nothing in the database. |
| Secrets, access | The command creates no user, membership or password. Access goes through the existing reviewed commands. |
| Randomness | `random` is used for demo data only, never for a secret. |
| Dependencies and licences | None added. `engine/synthetic.py` uses the standard library only. |

## Findings

### F1. Low, not blocking: the default location of the new tenant has no audit event

`backend/imports/demo.py:345`, through `backend/catalog/signals.py:12` and `backend/catalog/services.py:25`

`tenant.save()` triggers the signal that creates the default `Location`. That is a tenant-owned row, and no event names it. The signal is older than this task, but this command is the first production code that creates a tenant, so the gap becomes real here. The impact is small: the row always has the same code and name, and `tenant.created` is recorded in the same transaction.

**Required fix (this PR preferred):** in `create_tenant`, record the creation of the location inside `tenant_context(tenant)` and the same transaction, for example with `record_created(actor=None, obj=location)`. Test that a new tenant, also with `--empty`, has exactly one such event. If it is deferred, it needs a backlog task before any other code creates tenants.

### F2. Low, not blocking: `demo.load` accepts any tenant

`backend/imports/demo.py:351`

The command only passes the tenant it has just created. The function itself does not check that. Called from Python with an existing tenant, it added demo sales, purchases and stock beside that tenant's own data (confirmed, then rolled back). A later caller, such as the seed step of S6-10, could mix invented history into a real tenant, and forecasts would use it.

**Required fix:** make `load` refuse a tenant that already has items, suppliers or history, or make creating and loading one function so that no tenant can be passed in. Add a test.

### Info

- **I1. Files can remain after a failed write.** When the fourth file failed, the first three stayed in the folder and the tenant was undone. The next run refuses the folder, so nothing is hidden. One sentence in `docs/demo-data.md` would help.
- **I2. The command also runs in production.** It needs shell access with the production database settings. A demo tenant created there by mistake cannot be removed cleanly, because its audit events are permanent. The SOW does not decide this. Options for the owner: leave it as it is; require an extra confirmation flag when `DEBUG` is off; or refuse outside development and staging. S6-10 needs it on staging.

## Conditions on the merge

- CI green on PostgreSQL.
- F1 and F2 fixed here or recorded as backlog tasks.

## Follow-up (owning thread, not the reviewer)

- F1 fixed: `create_tenant` records `location.created`; tested with `--empty`.
- F2 fixed: `load` refuses a tenant that has any item, supplier, supplier part, sale, purchase or stock record; tested.
- I1 documented in `docs/demo-data.md`. I2: with `DEBUG` off the command refuses to run without `--allow-production`; a default the owner can change.
