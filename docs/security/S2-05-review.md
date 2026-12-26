# S2-05 security review: CSV and Excel import engine

Branch `claude/project-thread-w6lzep`, head 1e582f0, diff `origin/main...HEAD`. Reviewer: security agent.
Skipped: `.mo` files and the generated `frontend/src/api/schema.d.ts`.

**Method: code reading only.** Nothing was run in this review. The full suite passing on PostgreSQL is author-reported. The attack files below come from reading our code and the installed openpyxl 3.1.5 source. Memory figures are estimates. Each fix needs a test that fails on the current code.

## Verdict: BLOCKED

Findings 1, 2 and 3 must be fixed and re-reviewed. The limits meant to protect the worker's memory can be bypassed by a small crafted workbook, and a plain CSV has no such limit. The worker is shared by all tenants and also sends password-reset emails and flushes login failures (`accounts/tasks.py`).

Tenant isolation, the status machine, the all-or-nothing commit, bulk validation, roles and the edited guard tests are sound. Findings 4 to 7 are also required in this PR, but are small.

## Findings

### 1. Medium, blocking: the XML scan can be switched off by one namespace declaration

`backend/imports/readers.py:168` and `:176`

The scan creates expat with a space as namespace separator. Expat (2.4.5 and later) refuses a namespace URI that contains the separator, so `<worksheet xmlns="..." xmlns:x="a b">` raises `ExpatError` on the root element. Line 176 ignores that error, on the assumption that openpyxl stops at the same place. It does not: ElementTree uses `}` as its separator and accepts the URI.

`MAX_NODES`, `MAX_SMALL_PART_NODES` and `MAX_ROW_NODES` are then not applied to that part. Only the 100 MB uncompressed limit remains. One row can hold about 25 million `<c/>` elements, from a file that compresses to a small upload.

The DTD check is not affected, because a DOCTYPE comes before the root element.

**Required fix**
- Use the separator ElementTree uses (`}`).
- Fail closed: an `ExpatError` in a part that openpyxl may parse refuses the file. Exempt only parts that are certainly not XML, and do not decide by extension alone, because the workbook itself names its parts.
- Test: the namespace above plus an oversized row gives `too_complex` or `unreadable`.

### 2. Medium, blocking: the node limits trust the root tag and miss a single huge string

`backend/imports/readers.py:147-150`

- The stricter 300,000 limit is skipped when the root is named `worksheet` or `sst`. openpyxl does not check the root name of `xl/styles.xml`, `[Content_Types].xml` or the workbook part (`Serialisable.from_tree` reads the children only). A styles part with root `<sst>` gets the full 5,000,000 budget, and openpyxl builds one Python object for each `xf`. The estimate is several GB.
- In a real shared-strings part, nothing limits one `<si>`. A single `<si>` with about 2.5 million `<r><t/></r>` is held in memory whole. Rows have such a limit; strings do not.

**Required fix**
- Give the large budget only to parts that are actually read as a stream: the shared-strings part and the sheets, identified by how the workbook refers to them. Always apply the small limit to the fixed-name parts and the workbook part.
- Limit the nodes inside one `si`, as for one `row`.
- Tests: a styles part with root `sst`, and one oversized `si`.

### 3. Medium, blocking: a CSV has no limit on cells

`backend/imports/readers.py:129` and `:100`

Every value becomes a `Cell` object, and every row is kept before its width is compared with the header (`evaluate.py:186`). A 10 MB CSV of `a,a,a,...` holds about 5 million values, in one row or spread over many. The estimate is 0.5 to 1 GB from a file within every documented limit. It needs no special tool, so it can also happen by accident.

**Required fix**
- Refuse a header with more columns than a small fixed limit.
- For later rows, keep at most header width + 1 cells (enough to report `wrong_column_count`), or refuse the file above a total cell limit.
- Apply the same width rule to XLSX rows, where up to about 2.5 million cells are allowed today.
- Tests: one very wide row, and many wide rows.

### 4. Medium, required: one tenant can hold the worker processes for a long time

`backend/imports/readers.py:292-298`, `backend/imports/tasks.py:17`

The number of sheets is not limited. The workbook part can list tens of thousands of `<sheet>` entries that point to the same large part. openpyxl opens that part once for each entry, and so does our loop. The task runs until the 20-minute limit. The file is then deleted, so the upload can be repeated, and several can run at once. Password-reset emails and the login-failure flush wait in the same queue.

**Required fix**
- Refuse a workbook with more than a small number of sheets, counted before `load_workbook`.
- Open a task for `infra`: a separate Celery queue or worker for imports, and a worker memory limit. This part does not block the PR.

### 5. Low, required: one large Excel number fails the whole file

`backend/imports/entities.py:152`

`cell.value % 1` raises `decimal.InvalidOperation` when the integer part has more than 28 digits, for example `1E+30` in `lead_time_days`. `Column.parse` does not catch it, so the job ends in `job_failed` with no row or column. The Done-when line requires a row-level reason.

**Required fix:** test for a whole number without decimal context arithmetic, for example with `to_integral_value`, and report `max_quantity` or `not_integer`. Add an XLSX test.

### 6. Low, required: formula injection in the error report with a `;` list separator

`backend/imports/report.py`, `spreadsheet_safe`

Only the start of the value is checked. Spanish Excel commonly uses `;` as its list separator, and the CSV writer does not quote `;`. A rejected value such as `a;=cmd|'/c calc'!A1;` is written unquoted, and Excel then opens a cell that begins with `=`. Quoting every field is not enough, because Excel in that locale also splits after the closing quote of an earlier field.

**Required fix:** also neutralise a formula start that follows `;`, `,` or a tab inside the value. Add test cases.

### 7. Low, required: openpyxl warnings can write cell values to the log

`backend/imports/readers.py:260`

For a date cell outside the valid range, openpyxl calls `warn()` with the coordinate and the cell value. This goes to stderr and so to the worker log, with one line for each distinct value. The module promises that no customer data is logged.

**Required fix:** suppress openpyxl warnings while reading a workbook. Add a test.

### 8. Low, follow-up task: stored rejected values have no limit or expiry

`backend/imports/models.py:130`, `backend/imports/services.py:92` and `:351`

- `ImportRowError` rows and previews stay after a job is cancelled, failed or expired. One upload can store several hundred thousand rows, and upload and cancel can be repeated without limit.
- The open-jobs limit is a count without a lock, so parallel uploads can pass it.

**Required:** open a task for retention of errors and previews and for an upload rate limit. The retention time is an owner decision.

### 9. Info

- **Decision to confirm.** `StrictCharField` now refuses zero-width and blank characters everywhere, including item names and adjustment notes through the API. The backlog left this open (R-V4). State it in the PR as a choice for the owner. It also refuses joined emoji, and existing records whose SKU holds such a character can no longer be named in an import. Variation selectors (U+FE00 to U+FE0F, U+180B to U+180D) are still accepted, and they are invisible too.
- `readers.py:305` turns every exception into `unreadable`, including `MemoryError` and mistakes in our own code. Let `MemoryError` through, so that it ends in `job_failed` with a reference.
- `checking` and `running` are set without an audit event. I accept this: they are worker progress, and upload, check result, commit request, created rows, completion, failure, cancellation and expiry are all audited.
- openpyxl removes the text `x005F_` from shared strings, which is Excel's escape for an underscore. A value that really contains it would change silently. It is very unlikely; note it in the module.

## What was checked and is sound

| Area | Result |
|---|---|
| Raw-body exception | One view, one named parser, `application/octet-stream` only. Size is checked before and during the read, and a cut upload is refused. The body is read only after authentication and the role check. The API uses bearer tokens, so there is no CSRF path |
| Headers and downloads | The file name is strictly decoded and validated, and never reaches a response header or a path. Downloads use fixed names, `nosniff` and `no-store` |
| Roles | Reads need VIEW, writes EDIT_DATA, pinned for every import route |
| Foreign and missing ids | The same 404 body, tested for commit and cancel. Reads are in the cross-tenant harness |
| Tenant scope | All three models use the scoped manager. `TenantTask` requires `tenant_id`, refuses an unknown or inactive tenant, and restores the context. No `all_tenants()` |
| DTD and entity expansion | Refused in every part before openpyxl reads it. `defusedxml` is not a declared dependency, so this scan is the only protection |
| Status machine | Every change is conditional on the previous status. A repeated, late or cancelled task cannot import twice: the final status change is inside the commit transaction, and a loser rolls back |
| Stale preview | The commit checks the file hash, evaluates again and compares the digest. Unique and foreign-key races end in `stale_preview` with no rows |
| `validate_new_records` | Equivalent to `validate_record` for new rows. Field validators and `clean()` run for each row. Every CheckConstraint and UniqueConstraint of the six models is in the database. Relations are checked by the scoped `bulk_create` and NOT NULL |
| Lock order | Part, item, supplier, each in pk order with no-key locks, the same as the single-record checks. The job row comes last. No new cycle found |
| Audit | Rows and events share one transaction. Every created row is recorded with its values and the committing user. No change to the audit table or its grants |
| Logs and errors | Unexpected errors log the type and the traceback places, not the message. The Celery failure carries only the class name. Finding 7 is the exception |
| Approval integrity | Not touched. No purchase-order or approval code |
| Licences | openpyxl 3.1.5 and et_xmlfile 2.0.0 are MIT, confirmed in the installed metadata. The version is capped because a private class is used |

### Edited guard tests: not weakened

- `test_json_hardening.py`: the exception is one exact class with one exact parser list. The checks on `initkwargs`, `get_parsers` and actions still apply to it.
- `test_lock_order.py`: the count goes from 2 to 3 for the one new lock, and stays exact.
- `test_auth_tenant_context.py`: the `imports:` routes move to their own test, which pins permission and methods for each route.
- `harness/endpoints.py`: all object endpoints are registered. The two allowlisted views read no tenant data.

## Known and open, not findings

File storage in Postgres awaits the owner's answer. `imports.sweep` still has to be scheduled by `infra`; until then a job whose worker was killed stays in a working status, shown as stalled, until the tenant's next upload.

## To unblock

Fix findings 1 to 7 with tests, open the tasks named in findings 4 and 8, and request a re-review.
