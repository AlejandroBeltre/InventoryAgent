# S2-05 security review: CSV and Excel import engine

Branch `claude/project-thread-w6lzep`, first reviewed at 1e582f0, re-reviewed at 5c98346 and 02a9582, diff `origin/main...HEAD`. Reviewer: security agent.
Skipped: `.mo` files and the generated `frontend/src/api/schema.d.ts`.

**Method: code reading only.** Nothing was run in this review. The full suite passing on PostgreSQL is author-reported. The attack files below come from reading our code and the installed openpyxl 3.1.5 source. Memory figures are estimates. Each fix needs a test that fails on the current code.

## Final verdict: APPROVED (not blocked)

First review at 1e582f0: blocked on findings 1 to 3, with 4 to 7 also required. Re-review at 5c98346 (`git diff 1e582f0..5c98346`): findings 1 to 7 are closed, each with a test. It raised two new Low findings (10 and 11). Second re-review at 02a9582: both are closed, each with a test. No finding is open in the code; finding 8 is a follow-up task.

The later merge of `main` (f5fd477) brings in S2-33, which has its own review, and changes no backend file.

Both re-reviews were also code reading only. The author reports 888 import, catalog, history and i18n tests passing on PostgreSQL, and 50,000-row files taking under 25 s and about 240 MB. CI must be green before merge.

Conditions on the human merge:
- The follow-up tasks are in `docs/backlog.csv`: S2-35 (import queue, worker memory limit, sweep schedule; finding 4) and S2-36 (retention, upload rate limit, lock on the open-jobs count; finding 8). The author reports that the backlog thread is adding them. They were not in this branch at f5fd477.

## Re-review of 5c98346

| Finding | Status | Evidence |
|---|---|---|
| 1. Scan switched off by a namespace | Closed | The separator is `}` (`readers.py:214`) and `ExpatError` refuses the file (`:222`). Test with `xmlns:x="a b"` |
| 2. Limits trusted the root tag | Closed | `_Archive.open` scans every part before anyone reads it, including through `read`, with the small limit by default. The large limit comes only from `open_streamed`, used for strings and sheets. A part scanned as streamed is scanned again when read whole. One `si` is limited like one `row`, and nested ones do not reset the count. Depth is limited. Tests for each |
| 3. CSV without a cell limit | Closed | At most 1,000 values in a record and 50 header columns. Rows keep the cells under a header plus one stray. XLSX rows follow the same rule. Finding 11 was what remained, and is closed |
| 4. Unlimited sheets | Closed in code | At most 50 sheets, one part cannot back two sheets, and the node budget covers the whole workbook |
| 5. Large Excel integer | Closed | `to_integral_value`; `1e30` and `1e300` reject their row with `max_quantity` |
| 6. Formula after a separator | Closed | A formula start after `;`, `,` or a tab gets an apostrophe |
| 7. Cell values in warnings | Closed | Warnings are suppressed around the workbook and each row |
| 8. Retention and rate limit | Follow-up | Task S2-36 |
| 9. Info | Handled | `MemoryError` passes through, `x005F_` is decoded correctly, and variation selectors are refused. The author states that R-V4 is in the PR as the owner's choice; I did not check the PR text |

The new code was also checked for new problems. Only the manifest, strings, workbook, relationships and styles are parsed now, so other parts are never opened. A part that is opened still has its DTD refused first. Decoded escapes such as `_x0000_` or a lone surrogate reach the strict text field and are refused, and are escaped in reports. The guard tests were not changed again.

### 10. Low, closed in 02a9582: one start tag with millions of attributes

**Closed:** `_XmlScan.run` compares the bytes given to expat with `CurrentByteIndex` after each 64 KB chunk and refuses an unfinished token longer than 1 MB. ElementTree reads a part only after this scan. Tests: an oversized tag is refused long before its end, and a 5 MB text still passes. As found at 5c98346:

`backend/imports/readers.py:194-202` and `:219`

Attributes are counted in the start-element callback. By then expat has buffered the whole tag and Python has built the dictionary of its attributes. A tag with a few million distinct attributes fits in the upload limit. The estimate is several hundred MB, up to about 1 GB, for a short time before `too_complex` is raised. It needs a deliberately crafted file from a signed-in admin or buyer, and the worker memory limit of finding 4 would contain it.

**Required fix:** after each chunk, compare the bytes given to expat with `parser.CurrentByteIndex`, and refuse the part when an unfinished token is longer than about 1 MB. Test with one oversized tag.

### 11. Low, closed in 02a9582: a wrong header is refused only after all rows are read

**Closed:** `match_header` runs when the header is read, before any data row, so a row keeps at most the template's columns plus one stray cell. The rules and error codes are unchanged. Test for CSV and XLSX. As found at 5c98346:

`backend/imports/readers.py:116` and `backend/imports/evaluate.py`, `_match_header`

A header with up to 50 unknown columns is accepted while reading, so 50,000 rows of 51 cells are kept before the file is refused. The estimate is 300 to 500 MB. The largest template has 8 columns.

**Required fix:** refuse unknown and repeated columns when the header is read, before the rows.

## Findings of the first review (1e582f0)

Line numbers refer to 1e582f0. The current status is in the table above.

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
| Logs and errors | Unexpected errors log the type and the traceback places, not the message. The Celery failure carries only the class name. Finding 7 was the exception and is fixed |
| Approval integrity | Not touched. No purchase-order or approval code |
| Licences | openpyxl 3.1.5 and et_xmlfile 2.0.0 are MIT, confirmed in the installed metadata. The version is capped because a private class is used |

### Edited guard tests: not weakened

- `test_json_hardening.py`: the exception is one exact class with one exact parser list. The checks on `initkwargs`, `get_parsers` and actions still apply to it.
- `test_lock_order.py`: the count goes from 2 to 3 for the one new lock, and stays exact.
- `test_auth_tenant_context.py`: the `imports:` routes move to their own test, which pins permission and methods for each route.
- `harness/endpoints.py`: all object endpoints are registered. The two allowlisted views read no tenant data.

## Known and open, not findings

File storage in Postgres awaits the owner's answer. `imports.sweep` still has to be scheduled by `infra`; until then a job whose worker was killed stays in a working status, shown as stalled, until the tenant's next upload.
