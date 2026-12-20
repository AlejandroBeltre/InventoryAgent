# Sprint 1 retrospective

Written 2026-12-20, after the last Sprint 1 PR (#10) merged. The workbook schedules Sprint 1 for 2026-12-14 to 2026-12-27; the build ran from 2026-12-09, so the build work finished about a week before the sprint end date. Sprint 1 has no gate. The next gate is Gate 1 (end of Sprint 2): manual entry and CSV import working.

## Sprint goal

"Foundation: repo, CI, tenancy core, roles, data model, append-only audit log."

| Goal element | Task | Result |
|---|---|---|
| Repo | S1-02 | Done |
| CI | S1-04 | Done. Backend runs on PostgreSQL 16 |
| Tenancy core | S1-05, S1-06, S1-12 | Done. Tenant-scoped manager, cross-tenant harness, tenant-scoped Membership |
| Roles | S1-07, S1-12 | Done. Four roles plus the elevated approver, with a role matrix |
| Data model | S1-08, S1-09 | Done. Master data and history models |
| Append-only audit log | S1-10 | Done in code. NFR-4 also needs the human-created two-role database setup (see below) |

All six goal elements are delivered in code. One of them (NFR-4) is not fully met until you complete production steps.

## Numbers

| | Planned | Done |
|---|---|---|
| Tasks | 11 | 12 (S1-12 was added on 2026-12-20 from the S1-07 security review) |
| Points | 36 | 41 of 41 (the 5 extra points are S1-12) |
| Tests | none | 493 pass on PostgreSQL 16 in CI (6 Postgres-only tests are skipped on SQLite locally) |
| PRs merged | | 9 (#1 and #3 to #10; #2 was folded into #1) |

## Security review record

Five tasks were Security-critical (S1-05, S1-06, S1-07, S1-10, S1-12). Every one was blocked at least once, and every block was a real finding.

| Task | Reviews | High findings caught |
|---|---|---|
| S1-05 tenant scoping | 3 rounds | Cross-tenant foreign-key assignment; no enforcement of the scoped manager; bulk `update()` bypass |
| S1-06 harness | 2 rounds | A route reusing an allowlisted name escaped coverage; gate hard-coded the URL module |
| S1-07 users and roles | 2 rounds | None high. Case-sensitive email uniqueness (login denial of service); unscoped Membership |
| S1-10 audit log | 2 rounds | NFR-4 documented but not enforced for the real database role |
| S1-12 membership | 3 rounds | Deleting a user deleted memberships with no guard and no audit event |

What this says: the review gate is paying for itself. It also says Security-critical tasks cost two to three build-review rounds, so plan them at that weight.

## What went well

- Independent review found real holes that the builders' own tests missed, including some only visible by running probes.
- Loud failure held up: settings refuse to start without a secret, `/health` returns 503 and names the failing dependency, scoping raises instead of returning unscoped data, the audit service never swallows errors.
- CI on PostgreSQL caught problems SQLite hid, twice (migration ordering in S1-05, trigger behaviour in S1-10).
- Parallel agents in separate worktrees worked. The one integration failure (S1-06 fixtures against S1-12's guarded Membership) was caught because the merged result was tested before pushing.
- Decisions were forced into the open early: hosting, risky-PO rule, storage, retention, data sources, Chronos-2 licence, tenancy rules, the approval-flag permission.

## What went badly

- Local tooling gaps: no `make`, no usable Docker, so Postgres behaviour was only verified in CI and Docker Compose has never been run end to end.
- Process slips: agent definitions not loaded at the start, a stray nested repo, an empty `db.sqlite3` committed, and review reports left untracked in the working tree that then blocked a pull.
- Several tripwires (the import and code-scan tests) are evadable by design. The real controls are structural, and some of those are still open (see gates).

## Estimate check

Points do not say much from one continuous session. The useful signal is the review cost above: 5 Security-critical tasks took far more rounds than the 3 Standard ones. For Sprint 2, treat S2-01 (auth) and S2-03 (first endpoints) as heavy, and note they are gated by the items below.

## Gates that must clear before Sprint 2 work they block

| Gate | Blocks | Owner |
|---|---|---|
| Option B: tenant-required default permission for token or JWT logins, then S2-01 sets the tenant (decided 2026-12-20, not built) | S2-01 | backend-dev, own security review |
| Harness: differential check for numeric header leaks; per-endpoint token/JWT scenarios | First list endpoint (S2-03) | backend-dev |
| Test-only database reset (flush now hits the audit trigger) | Any transactional test | backend-dev |
| Two-connection Postgres concurrency test of the last-admin guard | First membership endpoint | backend-dev |
| Database trigger making Membership writable only through the service path (G1) | First membership endpoint, production data | backend-dev |
| Wire `check --deploy --fail-level ERROR` into deploy and start; second CI database role; grants runbook | First deployment | infra |

These are not yet rows in `docs/backlog.csv`. Adding them as tasks needs your OK.

## Human-only items

1. NFR-4 production setup: choose grant option A, B or C (security recommends A before real tenant data; B alone does not meet NFR-4), create the second Railway Postgres role and a separate `DATABASE_URL` for migrations, run the grants, and confirm whether the Railway user is a superuser.
2. Run `docker compose up --build` once and check `localhost:8000/health` (S1-03 was never verified at runtime).
3. Set branch protection on `main` (`docs/runbooks/ci-branch-protection.md`); the three CI checks now exist.
4. Decide where user-level and platform audit events live (the audit log needs a tenant, and some events have none), the offboarding and erasure policy (audit rows can never be deleted), and whether to add a hash chain.
5. Add S1-12 to `Inventory_MVP_Sprint_Plan.xlsx` by hand so the workbook and the CSV agree.

## Decided during Sprint 1

Railway hosting and Railway volume storage; risky POs need one elevated approver plus justification; setting the elevated flag is a distinct admin-only action; users with no tenant get a 403; one tenant per user; deactivated tenants are blocked; Membership is tenant scoped by structure; bootstrap may recover a tenant whose only admins are inactive; holidays from the Python `holidays` package; exchange rates from ECB daily rates; backups 30 days and audit log 7 years; one location per tenant; generic PO format; Chronos-2 weights are Apache-2.0 (go); `psycopg` LGPL-3.0 accepted. Still to verify when added: the `holidays` package licence.
