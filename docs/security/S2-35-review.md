# S2-35 security review: import worker, memory limit and sweep schedule

PR #64, branch `claude/project-thread-w6lzep`, reviewed at 9904d64, diff `origin/main...9904d64`. Reviewer: security agent.

**Method.** Code reading, plus real Celery workers on a copy of 9904d64 with a private Redis, SQLite and PostgreSQL 16 (Python 3.13, `DJANGO_DEBUG=1`). Docker containers and Railway were not run. I did not rerun the test suite: "2989 passed" is author-reported. CI must be green before merge.

## Verdict: BLOCKED

Finding 1 blocks: a `MemoryError` can stop the whole import worker, for every tenant, and nothing restarts it. Findings 2 to 4 are small and required in this PR. Finding 5 goes to S2-36. Finding 6 is information.

The main goal is met: imports are separated from emails and maintenance, and I found no route for an import task into the default queue.

## Findings

### 1. Medium, blocking: a MemoryError that leaves the task stops the whole import worker

`backend/imports/tasks.py:32-35` and `:45-48`, `backend/imports/services.py:398-412`, `docker-compose.yml:107`, `docs/runbooks/workers.md:23-31`

Celery treats a raw `MemoryError` as a failure of the worker itself. When a task ends with one, `celery/worker/request.py` (`on_failure`) raises it again in the main process, which stops with `Unrecoverable error` and exit code 1. The other running import is lost too.

The code relies on turning every `MemoryError` into `ImportCrashed`. That happens inside `except` blocks, while memory is still full. `_crash` also formats the traceback before it frees the frames. Any allocation there can fail again, and then the raw error escapes.

**Observed** with the documented worker command and the 640 MB limit:

| Case | Result |
|---|---|
| `evaluate` replaced by a loop that fills memory with small dictionaries (6 runs) | Every run: main process dead, exit code 1, jobs left in `checking` |
| The same with small lists, or with 8 MB blocks | `job_failed`, worker continues |
| Real `.xlsx` files, unchanged code, full worker (3 files) | Limit reached, `job_failed`, worker continues |
| Real `.xlsx` files, task called in one process, PostgreSQL (66 runs) | Every run that hit the limit gave `job_failed` |
| The same on SQLite | In at least 11 runs storing the failure ran out of memory again, and the job stayed in `checking` |

So I did not stop the worker with a real file. I still block on it, for two reasons:
- The limit is easy to reach. A valid 1.6 MB `.xlsx` with 50,000 supplier-part rows of long, wrong values passes 640 MB. The 240 MB in the runbook is not the peak for accepted files.
- The outcome then depends on which allocation fails, and the uploader controls that.

Compose sets no `restart`, and the runbook does not mention a restart policy. Imports would stay down for all tenants until someone notices. The sentence "the worker goes on" is not always true.

**Required fix**
- Never let a `MemoryError` reach Celery. An outer `except MemoryError` in both tasks that ends the child process with `os._exit(1)` works: in my trial the main process survived, Celery reported `WorkerLostError`, and the sweep would then fail the job as `stalled`. Another way is fine if it passes the test below. It must also cover `TenantTask.__call__`.
- In `_crash`, clear the frames before formatting the traceback. The format needs only the code and line numbers. This alone is not enough: with only this change the worker still died in 2 of 2 runs.
- Give `worker`, `worker-imports` and `beat` a restart policy in Compose, and name the Railway restart policy in the runbook.
- Test: a `MemoryError` raised while the failure is being handled does not leave the task as a `MemoryError`.
- Correct the runbook: the 240 MB is for an ordinary file, and a lost child ends as `stalled`.

### 2. Low, required: the import worker starts without a limit when the variable is missing

`backend/config/settings.py` (`WORKER_CHILD_MEMORY_MB`, default 0) and `backend/config/celery.py`, `_limit_worker_memory`

A wrong value stops the start, and a limit that cannot be set stops the worker with exit code 1 (I tested this). A missing variable gives no limit and no message. On Railway a person sets this by hand on one of three services, so forgetting it is likely. With `-P threads` or `-P gevent` the signal is never sent, so the variable is set but has no effect. I confirmed this for `threads`; `solo` and `prefork` apply it.

**Required fix:** a worker that reads the `imports` queue without an active limit must say so. Either refuse to start when `DJANGO_DEBUG` is off, or log an error at start. State in the runbook that only the prefork pool is supported. Add a test.

### 3. Low, required: one failing tenant stops the sweep for all tenants after it

`backend/imports/tasks.py`, `sweep_imports`

The loop has no isolation per tenant. I made the first tenant's job raise: the task failed, and the second tenant's stalled job was not touched. Tenants run in id order, so it would fail at the same place every hour. The code is older than this PR, but this PR makes the sweep the only thing that ends a killed import, so it matters now (NFR-1).

**Required fix:** catch the error for each tenant, log the tenant id and the error class, continue, and raise at the end so that the task is still recorded as failed. Test with two tenants.

### 4. Low, required: the runbook leaves out the database role check at start

`docs/runbooks/workers.md:9-11` and `:52-59`

`audit-database-roles.md` (Railway step 4) requires `python manage.py check --deploy --fail-level ERROR` before a worker starts. The commands in the new table do not have it, and the Railway steps tell the human to use that table. Celery does not run this check itself. A worker given the owner role would start without any message, against rule 5 and NFR-4.

"Copy the variables of the API" also needs a limit: never `OWNER_DATABASE_URL`.

**Required fix:** put the check in front of the Railway start commands of all three services, and name `OWNER_DATABASE_URL` as a variable that must not be there.

### 5. Low, follow-up in S2-36: one tenant can still delay the imports of the others

`docker-compose.yml:107`, `backend/imports/models.py:52`

Two slots serve all tenants, first come first served. One tenant may have 10 open jobs, each allowed up to 20 minutes. Waiting jobs count as silent after 30 minutes, so another tenant's untouched upload can be failed as `stalled` and its file dropped. The hourly sweep makes this happen without a new upload. Uploading and cancelling in a loop also adds messages without limit; each is small (ids only) and ends at once when it is read.

This needs slow files, and S2-05 limits those. It does not affect emails.

**Required:** add to S2-36, next to the upload rate limit: a limit on running or queued imports per tenant, and a separate, longer limit for a job that is still waiting. No change here.

### 6. Info

- `docker-compose.yml:25` publishes Redis on all interfaces without a password, while Postgres is bound to 127.0.0.1. Anyone on the same network could queue tasks for any tenant. It is older than this PR and local only. Bind it to 127.0.0.1 when the file is next changed. On Railway, Redis must have no public address.
- `beat` needs Redis, not the database. It gets the restricted role, which is acceptable.
- If `beat` stops, nobody is told. The runbook says so. An alert belongs with the job-health view (NFR-9).

## The questions asked

| Question | Answer |
|---|---|
| Can an import starve or crash the default worker? | No. Separate process, queue and memory. They share only Redis and Postgres |
| Can an import task reach the default queue? | No. Both are routed by name in settings, the only caller uses `.delay`, and no code sets a queue. The router gave `imports` for both and `celery` for the sweep and the flush |
| Can imports exhaust Redis? | Not in practice. Messages hold ids only, files are in the database, results expire after one day. See finding 5 for the missing rate limit |
| Does the memory limit fail closed? | Yes when it is set and cannot be applied. No when it is missing (finding 2) |
| Do killed tasks loop? | No. Tasks are acknowledged before they run, and a repeated message changes nothing because every status change is conditional. Messages that had not started are delivered again, which is right |
| Database role of the new services | `inventory_app` in Compose for both, with `AUDIT_REQUIRE_RESTRICTED_ROLE=1`. No owner credential. See finding 4 for Railway |
| Does `_crash` leak or hide anything? | No leak: type, places and reference only, as before. `clear_frames` runs after the log entry, and the error is still raised. Its order is part of finding 1 |
| Secrets | None added. Compose holds only the known development values |
| Sweep schedule | Hourly at minute 17 UTC, expires after 55 minutes, runs on the default worker, so it works when the import worker is down |
| Memory sizes | 2 x 640 MB plus the parent fit in 1.5 GB, and swap is off |
| Tenant isolation, approval, audit | No new endpoint, model, mutation or grant. The sweep enters each tenant's context |
| Dependencies | None new. The tests import PyYAML (MIT), which already comes with drf-spectacular |

`accounts.flush_login_failures` is not scheduled here. The runbook and S3-10 both say so. It stays required before the first deploy.

## For the re-review

Fix findings 1 to 4, each with a test where one is named, and add finding 5 to S2-36. I will repeat the small-dictionary run against the fix.
