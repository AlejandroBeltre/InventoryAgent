# S2-37 security review: the app role cannot delete client records

- Reviewed: commit `3d6c8ec` on `claude/project-thread-p3vdu0` (`git diff origin/main...HEAD`, 6 files), 2026-12-27. Closes finding 7 of `S2-22-review.md`.
- By reading only. The reviewer ran nothing except git. Statements about PostgreSQL behaviour are reasoned from the code. Results reported by the coordinator are listed at the end.

## Verdict: APPROVED (not blocked), on condition that CI is green on this PR

After the grants script runs, the app role has no way in this repository to erase a row of the eight tables. No code on `main` needs that right. There are three Low findings and one Info. Findings 1 and 2 must be closed before the first deploy (S3-10).

## Can the app role still erase a row?

| Route | Result |
|---|---|
| Direct or PUBLIC grant | No. Step 2 grants DELETE and step 4 revokes it in the same transaction, so no other session sees it granted. Grants to PUBLIC are revoked in step 1 |
| TRUNCATE, also with CASCADE from another table | No. The script never grants TRUNCATE. PostgreSQL also checks the right on every table that CASCADE reaches |
| Foreign key cascade | No. All foreign keys from these tables are `PROTECT`, and Django 5.2 creates no `ON DELETE CASCADE` in the database. Deleting a location or tenant that is in use is refused |
| Functions, triggers, views | No. The migrations create no `SECURITY DEFINER` function and no view. The trigger functions run with the caller's rights |
| Ownership, DROP, ALTER | No. The OWNER role owns the tables, and the app role has no CREATE on the schema |
| Sequences | They cannot remove a row |
| Membership in another role | Not in local or CI. On Railway the human creates the role; runbook step 5 and `audit.E001` would show such a membership |
| UPDATE | Kept, because soft delete needs it. It cannot remove a row, but it can overwrite the values (finding 3) |

## Other questions

| Question | Result |
|---|---|
| Atomic | Yes. One transaction, with `ON_ERROR_STOP` set inside the file |
| Idempotent | Yes. A second run grants and revokes again before it commits |
| Fail-closed | Yes. An unlisted table with `deleted_at` aborts the script before any grant. The unit test compares the list with the models in both directions, which also catches a wrong or renamed table name |
| Code that needs DELETE here | None. The production deletes are on throttle, token, MFA, login-window, membership and import-file tables. The import engine deletes only stored import files, and the demo data command deletes nothing. Client querysets and models refuse `delete()` |
| Soft delete still works | Yes. It needs UPDATE, and so does the triggers' `FOR KEY SHARE`; both are kept |
| CI script, error handling | Sound. A refused statement must also show the expected error, so a lost connection does not count as a pass. A failed `$(...)` gives an empty value and fails the comparison. The probe table is dropped on exit, and the exit status is kept. One loose match: finding 4 |
| Secrets, injection | None. The credentials are the throwaway CI ones. Table names come from the catalog, the role name is quoted with `%I`, and the workflow uses no pull request text |
| Railway | Nothing is applied. The runbook says the check script must never run there |

## Findings

### 1 (Low, before the first deploy): nothing checks this rule in production

`docs/runbooks/audit-database-roles.md:83-93`, `backend/audit/checks.py:58`.

CI proves the rule for the CI role only. The start check `audit.E001` covers only the two audit tables, and so does the privilege query in the Railway steps. A role that inherits broad rights, such as the owner's or `pg_write_all_data`, is caught, because it also gets rights on the audit tables. A right on the client tables alone is not: after an older grants script (finding 2) or a manual grant, the api starts with DELETE and nothing reports it.

Required fix (`infra`): add a `has_table_privilege` query for DELETE and TRUNCATE on the eight tables to Railway step 5, with `false` expected for each. Recommended as well: at the end of `db-grants.sql`, before `COMMIT`, raise an exception if the app role still has either right on a listed table. That stops the deploy instead of relying on a manual step, and also catches inherited rights.

### 2 (Low, before the first deploy): a rollback can give DELETE back

`docs/runbooks/audit-database-roles.md:95-102`.

The rollback advice is to redeploy the previous image. If the `migrate` service also goes back to a version older than S2-37, its older grants script runs again and grants DELETE on the eight tables. The advice for wrongly applied grants names only the audit tables.

Required fix (`infra`): say that the current grants script must be run again after any rollback of the `migrate` service past S2-37. Add the matching `REVOKE DELETE, TRUNCATE` for the client tables to the "applied wrongly" step.

### 3 (Low): the runbook promises slightly more than the database enforces

`docs/runbooks/audit-database-roles.md:54-55`, `docs/runbooks/support-deletion.md:64-65`.

"Client records are never erased" is true for rows, not for their contents. The app role can still UPDATE every column, including `deleted_at`, so raw SQL as that role could blank or hide a record without an audit event. Only the Python rules and tests prevent that.

Required fix (`infra`): say that the database stops the app role from removing rows, and that UPDATE and the audit event for it remain rules of the application.

### 4 (Info): one error match accepts a different table

`.github/scripts/check-client-tables-no-delete.sh:23`.

The match for `catalog_supplier` also accepts an error about `catalog_supplierpart`. If the app role had TRUNCATE on the first table only, the `CASCADE` statement would fail on the second and the script would report the first as safe. Nothing could be erased in that state, and the DELETE proof is not affected.

Suggested fix (`infra`): match the whole name, for example with `grep -qw`.

## Results reported by the coordinator, not by the reviewer

On PostgreSQL 16: the check script fails with the grants from `main` ("the app role ran: DELETE FROM catalog_item") and passes twice in a row with the new ones. `check --deploy` as the app role reports no error. `tests/test_soft_delete.py`: 63 passed.

## Runs I ask for

1. The full CI on the PR, including the new step. The approval depends on it.
2. If the check inside `db-grants.sql` is added (finding 1): grant `pg_write_all_data` to a test app role and run the script. I expect it to abort.

## Actions

| Finding | Severity | Owner | When |
|---|---|---|---|
| 1 | Low | infra | This PR preferred; at the latest before S3-10 deploys |
| 2 | Low | infra | This PR preferred; at the latest before S3-10 deploys |
| 3 | Low | infra | This PR preferred (documentation) |
| 4 | Info | infra | Optional |

As a Security-critical task, the PR still needs the human's line-by-line review.

## Re-review (commit 12de909, PR #63)

Scope: `git show 12de909`. The sections above describe 3d6c8ec, and line numbers have moved. Again by reading and git only.

**Final verdict: APPROVED (not blocked). Merge only with green CI on this commit.** All four findings are closed. I found no new problem that needs work in this PR; there is one Info note below.

| Finding | Status | Why |
|---|---|---|
| 1. No check in production | Closed | Step 5 of `db-grants.sql` runs in the same transaction, after the revokes and before `COMMIT`. It fails if the app role has DELETE or TRUNCATE on any listed table, inherited rights included, and the error rolls everything back. A table that does not exist yet is skipped. Railway step 5 has a query over every table with `deleted_at`, and says that `audit.E001` does not cover them |
| 2. Rollback | Closed | The rollback section names the client tables, asks for the current grants script, and covers a `migrate` service older than S2-37 |
| 3. Wording | Closed | Both runbooks say that the row is protected and the contents are not |
| 4. Loose match | Closed | `grep -qw` no longer accepts `catalog_supplierpart` for `catalog_supplier` |

**New CI case.** It grants `pg_write_all_data` to the app role and expects the script to abort with the new message, so another error does not count as a pass. The probe table is dropped first, so the older check cannot cause the abort. The grant is taken back on exit, also after a failure.

### Note (Info, no change needed to merge)

Step 5 sees rights that the app role holds or inherits. It does not see a membership granted without inheritance, which the role could still use through `SET ROLE`. The membership query in Railway step 5 ("APP must be a member of no role") covers that case, so the human must not skip it.

### Results reported by the coordinator, not by the reviewer

On PostgreSQL 16: the check script passes with the new case, and the app role has no memberships afterwards. This is run 2 from the list above. The grants script also passes on an empty database. The new runbook query, run as the app role, lists the eight tables, each false.

Run 1, the full CI on the PR, is still a condition of this approval. The PR also still needs the human's line-by-line review, as a Security-critical task.
