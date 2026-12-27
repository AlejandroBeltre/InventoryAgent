# Runbook: background workers and scheduled tasks (S2-35)

Three processes run from the backend image, next to the API. None of them has a public address.

| Process | Command | Does |
|---|---|---|
| `worker` | `celery -A config worker -Q celery --loglevel=info` | Emails, the login-failure flush, the import sweep |
| `worker-imports` | `celery -A config worker -Q imports --loglevel=info --concurrency=2 --prefetch-multiplier=1 --max-memory-per-child=400000` | Checks and commits uploaded files, nothing else |
| `beat` | `celery -A config beat --loglevel=info --schedule=/tmp/celerybeat-schedule` | Sends the scheduled tasks. Run exactly one |

Why two workers: reading a 10 MB file can take minutes and hundreds of MB, and a hostile file will use
all it is given. With its own worker, a bad file can only delay or stop other imports. Password-reset
emails and the login-failure flush keep running.

All three restart when they stop (`restart: unless-stopped` in Compose, a restart policy on Railway).

The queue of each task is in `CELERY_TASK_ROUTES` (`backend/config/settings.py`). A worker reads only the
queues after `-Q`. An import with no worker on the `imports` queue stays queued, and the sweep marks it
failed (`stalled`) after 2 hours.

## Memory

Three limits, from the inside out:

1. `WORKER_CHILD_MEMORY_MB=640`: what one worker process may allocate. Past it the import ends as
   `job_failed` with a reference, and no rows are imported. This is the limit that normally acts. If there
   is not even memory to store that failure, the process ends and Celery starts another one: the log shows
   `WorkerLostError`, or `ImportCrashed('MemoryError')` with no reference, and the sweep marks the import
   failed (`stalled`), up to 90 minutes later. Other imports go on in both cases.
   A worker that reads the `imports` queue refuses to start without this variable, or with a pool other
   than Celery's default (`prefork`), which would ignore it. In debug mode it logs the problem and starts.
2. `--max-memory-per-child=400000` (KB): a process that is still larger than this after a task is
   replaced. Celery looks only between tasks, so this alone would not stop a heavy file.
3. The memory of the container or service: 1.5 GB. That fits two processes of 640 MB and their parent. If
   it is ever reached, the system kills the process. Its import then stays "running" until the sweep
   marks it failed (`stalled`). A lost task is not run again, so one file cannot kill the worker in a
   loop.

Measured on 2026-12-26: an ordinary file of 50,000 rows, the most that is accepted, peaked at about
240 MB. That is not the worst case. A file of that size with a long, wrong value in every row can need
more than 640 MB, and then it fails as described above.

To allow more parallel imports, raise `--concurrency` and the service memory together:
concurrency x 640 MB, plus 256 MB.

## Schedule

The schedule is `CELERY_BEAT_SCHEDULE` in `backend/config/settings.py`, so a change goes through a pull
request.

| Task | When | Does |
|---|---|---|
| `accounts.flush_login_failures` | Every 5 minutes | Writes the failed logins of each ended 15-minute window to the audit log, one event per account, network and reason |
| `imports.sweep` | Every hour, at minute 17 (UTC) | Fails imports whose worker went silent for 30 minutes, or that waited 2 hours for a worker. Drops uploaded files that nobody used for 24 hours. Removes the preview and the rejected values of imports that ended 30 days ago |

If the import sweep fails for one tenant, the others are still swept. The task then ends as failed
(`SweepFailed`), and the log of `worker` names the tenant.

Two `beat` processes would send every task twice. These two can run twice without harm, but do not
rely on that for later ones.

## Limits of imports (S2-36)

They are `IMPORT_*` in `backend/config/settings.py`. Per tenant: 10 uploaded files kept at once, 3 imports
waiting or running, 30 uploads in an hour.

`IMPORT_DETAILS_RETENTION_DAYS` (default 30) can also be set as a variable, on the API and on `worker`,
with the same value. A shorter time removes more at the next sweep, and nothing brings it back. The import
itself stays, with its counts and the name, size and hash of the file. The audit log keeps the same, and
the imported rows.

## Railway (the human does this, in S3-10)

Create three services from the same repository and `backend/Dockerfile` as the API. For each one:

1. Set the start command: the one from the table above, behind the database role check that
   `audit-database-roles.md` requires. The shell is needed for `&&`. For example, for `worker`:

       /bin/sh -c "python manage.py check --deploy --fail-level ERROR && exec celery -A config worker -Q celery --loglevel=info"

2. Copy the variables of the API, with the restricted database role in `DATABASE_URL`. `OWNER_DATABASE_URL`
   must never be on these services.
3. Under Settings > Deploy, set the restart policy to Always. The default gives up after 10 restarts.
4. Do not add a domain or a health check path: these processes answer no HTTP.

Then:

- Redis must have no public address: whoever reaches it can start tasks.
- On `worker-imports`, set `WORKER_CHILD_MEMORY_MB` to `640`. Under Settings > Deploy > Replica Limits, set
  the memory to 1.5 GB, or the nearest value offered.
- On `beat`, keep one replica. If `beat` stops, nothing is swept, failed logins can stay out of the audit
  log, and nobody is told, so check it after each deploy.

Cost: Railway bills the memory in use, not the limit. Idle, each of the two workers holds the Django
process and its children, and `beat` holds one process. Measure this on the first deploy.

## Check that it works

    celery -A config inspect active_queues     # one worker on "celery", one on "imports"
    celery -A config call imports.sweep        # its result is in the log of `worker`

The log of `beat` shows `Scheduler: Sending due task imports.sweep` every hour.

## An import is stuck

1. "Queued" for minutes: each tenant can have 3 imports waiting or running, so others may be first. Is
   `worker-imports` running, and does its log show the `imports` queue?
2. "Checking" or "running" for more than 30 minutes: the worker was killed. The sweep marks the job failed
   within the hour, and the person can upload the file again. No rows were imported.
3. `job_failed` with a reference: search the reference in the log of `worker-imports`. `MemoryError` means
   that the file needed more than its share: ask the client to split it.
