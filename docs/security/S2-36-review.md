# S2-36 security review: import retention, upload rate and limits on open imports

PR #65, branch `claude/project-thread-w6lzep`, first reviewed at 137bf65 (diff `origin/main...137bf65`), re-reviewed at d755be2 (diff `137bf65..d755be2`). Reviewer: security agent.
Skipped: `.mo` files and the generated `frontend/src/api/schema.d.ts`.

**Method.** Code reading, plus runs on a copy of 137bf65 with a private PostgreSQL 16: the import, lock-order and worker tests (316 passed), and my own scripts connected as the restricted role `inventory_app` after `db-grants.sql`. I did not run the full suite. CI must be green before merge.

## Final verdict: APPROVED (not blocked) at d755be2

First review at 137bf65: blocked on finding 1, with 2 and 3 also required. All three are closed at d755be2, each with a test. No finding is open in the code.

Conditions:
- CI is green before the merge.
- **S2-36 is not Done until the owner confirms the retention time** (finding 4). The merge may go first, because nothing is deployed yet. The backlog must record the open confirmation in S2-36 and as a "before the first deploy" item in S3-10. The coordinator says this will be asked for; it is not in the branch at d755be2.

## Re-review of d755be2

| Finding | Status | Evidence |
|---|---|---|
| 1. Sheet names survive | Closed | `OWN_PARAMS` lists the three codes with safe parameters, and the parameters of every other code are cleared. I checked the three: template keys and a number. Tests with real files for both quoting errors, and one for every code in `JOB_MESSAGES`. The runbook and the PR now say that the file name, size and hash stay |
| 2. Retry after the file was dropped | Closed | The job is read again under the lock, `can_commit` is checked on that, and the update requires `has_file=True`. Test with a job read before the sweep |
| 3. Empty report during the removal | Closed | The report is built first, then the job is read again and refused with 410. Test with the removal in between |
| 4. Retention time | Open, owner | See the conditions |
| 5. Info | One point handled | A commit request now sweeps first, so killed imports no longer hold a place for up to 90 minutes. The other points stay as they are |

I ran the import, lock-order and worker tests of d755be2 on PostgreSQL: 333 passed. The new tests fail on the service and view code of 137bf65, as they should.

The changes were also checked for new problems. The sweep runs before the transaction, so the lock order is unchanged. It covers only the caller's tenant. If it expires the very job that is being committed, the answer is a 409, and nothing is imported.

## Findings of the first review (137bf65)

The text below describes 137bf65. The current status is in the table above.

### 1. Medium, blocking: sheet names from the file survive the removal

`backend/imports/services.py:54` (`TEXT_FROM_FILE`) and `backend/imports/readers.py:440-441`

`TEXT_FROM_FILE` holds only `unknown_columns`. A workbook with data on several sheets fails with `multiple_sheets`, and its `error_params` holds up to 10 sheet titles from the file. Sheet titles are often names of clients or people.

**Observed:** a workbook with the sheets "Cliente Perez SA" and "Salarios 2026", ended 40 days ago. After `remove_details` the job has `details_removed_at` set, and `error_params` still holds both titles. The API returns them, also inside the error message.

It blocks because `details_removed_at` is set. A later fix would never visit these jobs again without a data correction. The PR text also says that quoted column names are removed and does not mention sheet names.

**Required fix**
- Clear `sheets` for `multiple_sheets` too.
- Make it fail safe: list the error codes whose parameters are known to be free of file text, and clear the parameters of every other code. A test should go through every `FileProblem` code, so that a new one cannot be forgotten.
- Test with two named sheets.
- Say in the runbook what stays: the file name, its size and its hash, in the job and in the audit log. A file name can hold a client's name too. The PR and the runbook say only that "the import" stays.

### 2. Low, required: a retry can be accepted after its file was dropped

`backend/imports/services.py`, `request_commit`

`can_commit` is checked on the job as it was read before the lock. The update then checks only the status. When the sweep drops the file of a failed job, its status stays `failed`, so the update still succeeds. Waiting for the new lock makes the window longer.

**Observed:** job read, file dropped by `sweep`, commit requested: accepted. The commit then failed with `job_failed`. The job ended with `has_file` true, no stored file and `can_commit` true, so it invites a retry that can never work and counts as an open import for another 24 hours. Nothing is imported and no limit is passed. The same can happen after a second retry ended in `stale_preview`.

The removal itself is safe: its update repeats all its conditions, so it cannot touch a job that is queued or still has its file.

**Required fix:** read the job again after `_lock_tenant` and check `can_commit` on that, and require `has_file=True` in the update. Test with a job object read before the sweep.

### 3. Low, required: a report requested during the removal is empty instead of a 410

`backend/imports/views.py`, `error_report`

The check runs before the report is built. If the removal commits in between, the caller gets status 200 and a file with only the header line. I reproduced this in the service with a job read before the removal. The PR promises "never an empty list", and `ImportErrorViewSet.list` already has the right order: read first, then check.

**Required fix:** build the report, then read the job again and check. Add a test.

### 4. Owner decision: the retention time is not confirmed

`backend/config/settings.py`, `IMPORT_DETAILS_RETENTION_DAYS`

The backlog says "Do not choose the retention time", and the Done-when line names "the retention time the owner chose". The PR states openly that 30 days is only a default. The removal cannot be undone, and it starts with the first sweep on a database that has imports older than that.

**Required:** S2-36 is not Done until the owner confirms the number, and it must be confirmed before the first deploy (add it to S3-10). The other three numbers (30 uploads, 3 in progress, 2 hours) are listed in the PR for the same answer.

### 5. Info, no change required

- **Cancelling frees a place before the worker is free.** A cancelled check runs on until its next progress update, and there is none while the file is being read. One tenant can so have two cancelled checks on the worker and three more waiting. The upload rate and the first-come order keep the delay for others short.
- **Retries of a failed commit have no hourly limit.** They need a file that passes the check and fails in the commit. At most three wait or run at once, so others still get their turn.
- **A commit request does not sweep first; an upload does.** After three killed imports, a tenant's commit requests get a 409 until the hourly sweep, for up to about 90 minutes. An upload or a cancel frees them sooner.
- `GET /api/import-errors/` without `job` leaves out the removed rows without a note. With `job` it answers 410. State this in the API description when it is next changed.
- The 429 comes after the whole file was received, so the limit saves storage and worker time, not bandwidth.

## The questions asked (answers at 137bf65)

| Question | Answer |
|---|---|
| Can parallel requests pass a limit? | No. Both paths lock the tenant row before counting, and the new count sees what the previous holder stored. In a 40-second run with 13 threads (uploads, commits, cancels, workers, tenant changes) the working count never passed 3 |
| Can cancelling pass a limit? | Not the upload rate: cancelled jobs count, and jobs are never deleted. See finding 5 for the worker |
| Can a retry pass a limit? | No. It takes the lock and counts. Finding 2 is about its other conditions |
| Deadlocks | None found. No error in the run above, which included `SELECT ... FOR UPDATE` on the tenant as `accounts/services.py` does it. The new path holds no lock when it asks for the tenant. The worker only takes the foreign-key share lock on it, which does not conflict. Nothing that holds a job row waits for the new lock |
| Do customer values survive? | `preview` and the row errors are removed. `warnings` hold counts, row numbers and an import id only. `missing_columns` and `duplicate_columns` hold template keys. Sheet names survive (finding 1, closed at d755be2). The file name stays |
| Removal racing a retry or commit | Safe. The conditions are repeated in the update, in one transaction with the deletion and the audit event |
| Restricted database role | Works. The lock, the deletion and the audit insert all ran as `inventory_app`. No grant changes, and the import tables are not in the no-delete list |
| Tenant isolation | Every new query uses the scoped manager. `Tenant` is read by the current tenant's id only. Limits are per tenant, with tests |
| Audit event | `import.details_removed`, no actor, with counts and the retention time, no values. Written once, in the same transaction |
| Does the 410 leak another tenant's job? | No. The job is looked up in the caller's tenant. A foreign id gives the same empty list as an id that does not exist, and the report gives the same 404 |
| Migration | One nullable column, no table rewrite. The old code can run beside it. No missing migrations |
| Waiting and started limits | 120 and 30 minutes, tested on both sides. A job that is given up while waiting is not run later |
| Guard test | `test_lock_order.py` gets one exact new entry. Not weakened |
| Secrets, dependencies | None added |

Finding 5 of the S2-35 review is implemented: three imports in progress per tenant, and a longer limit for waiting jobs.
