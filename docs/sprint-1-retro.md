# Sprint 1 retrospective (interim)

Written 2026-12-09. The workbook schedules Sprint 1 for 2026-12-14 to 2026-12-27, so the sprint has not started on the calendar; work began early. This is a mid-sprint review, not a close-out. Sprint 1 has no gate. The first gate is Gate 1 (end of Sprint 2): manual entry and CSV import working.

## Sprint goal

"Foundation: repo, CI, tenancy core, roles, data model, append-only audit log."

| Goal element | Status |
|---|---|
| Repo | Done (S1-02) |
| CI | Done (S1-04), green on PostgreSQL 16 |
| Tenancy core | Built and security-approved (S1-05); proof across every endpoint waits on S1-06 |
| Roles | Not started (S1-07) |
| Data model | Not started (S1-08, S1-09) |
| Append-only audit log | Not started (S1-10) |

Three of six goal elements are delivered.

## Numbers

| | Planned | Done |
|---|---|---|
| Tasks | 11 | 6 (S1-01, S1-02, S1-03, S1-04, S1-05, S1-11) |
| Points | 36 | 15 (42%) |

Remaining 21 points: S1-06 (5), S1-07 (3), S1-08 (3), S1-09 (5), S1-10 (5). Security-critical remaining: S1-06, S1-07, S1-10 (13 points).

## What went well

- The review gates worked. The `security` agent blocked S1-05 twice. It found a cross-tenant foreign-key leak, an unenforced manager rule, and later a bulk `update()` path that bypassed the fix. All were fixed before merge.
- Loud-failure rules were applied from the start: settings refuse to load without a secret key, `/health` returns 503 and names the failing dependency, scoping raises instead of returning unscoped data.
- CI caught a PostgreSQL-only failure that SQLite hid locally.
- Open decisions were forced into the open: hosting (Railway), risky-PO rule, storage, Chronos-2 licence, and four tenancy choices.

## What went badly

- A security-critical task cost roughly four build-review rounds. S1-05 was estimated at 5 points.
- Local tooling gaps meant checks ran on SQLite only and Docker Compose was never run: `make` is missing and Docker Hub pulls failed.
- Process slips: the new agent definitions were not loaded at the start, an empty nested git clone sat in the repo, and `git add -A` committed a stray `db.sqlite3`. CLAUDE.md and the SOW disagreed on hosting until the owner resolved it.
- One dependency licence needs a standing decision: `psycopg` is LGPL-3.0, accepted by the owner. 12 MPL-2.0 and 1 CC-BY-4.0 frontend packages are untraced.

## Estimate check

Not enough data to re-estimate by velocity: the work was one continuous session, not a two-week sprint. The useful signal is that Security-critical tasks take several review rounds. Treat S1-06, S1-07 and S1-10 as at least as heavy as S1-05 when planning Sprint 2.

## Risks for Sprint 2 and Gate 1

- Sprint 2 (auth, MFA, data entry, CSV import) depends on S1-07, S1-08 and S1-09. Slippage in Sprint 1 moves Gate 1.
- Review bandwidth: three Security-critical tasks each need a `security` review and a line-by-line human review.
- Rules the import task inherits from S1-05: use `bulk_create` and `save()`, never `bulk_update` on foreign-key columns; a refused `bulk_update` poisons an enclosing transaction.
- Items still unverified: Docker Compose end to end, and any Celery tenant context (needs a base task taking an explicit `tenant_id`).

## Decisions owed by the human

1. Run `docker compose up --build` and check `localhost:8000/health`, or accept S1-03 as unverified.
2. Set branch protection on `main` (`docs/runbooks/ci-branch-protection.md`); the three CI checks now exist.
3. Optional: database-level tenant enforcement. Decided for now: code-level checks only (option A); revisit before the first real client.

## Decided 2026-12-09

S1-01 answers: no pilot yet (about 5,000 SKUs per tenant, 2 to 3 tenants as planning defaults); holidays from the Python `holidays` package; exchange rates from ECB daily rates; backups kept 30 days and the audit log 7 years; one location per tenant; generic PO format. Also: Railway hosting; Railway volume for imports and PDFs; risky POs need one elevated approver plus justification; users with no tenant get a 403; one tenant per user; deactivated tenants are blocked; Chronos-2 weights are Apache-2.0 (go).
