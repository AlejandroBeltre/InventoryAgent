# S2-29 security review: decimal quantities

Branch `claude/project-thread-jb5907`, head 19ff935, against origin/main (aa4c739). Reviewed 2026-12-26.

## Verdict: BLOCKED. F1 and F2 must be fixed, then re-reviewed. Both fixes are small.

The API path is sound: I found no way for an API client to get a value rounded, or a float stored. Both blocking findings are silent rounding on paths outside the API, which the code says cannot happen. No tenant-isolation, authentication, approval or audit-integrity regression was found.

## How this was checked
By READING the diff, the surrounding code and the installed Django 5.2.20 and DRF sources only. I ran NO tests, no migration, no linter and no probe, on SQLite or PostgreSQL. Not run by me: `tests/test_decimal_quantities.py`, `tests/test_cross_tenant_endpoints.py`, `tests/test_history_api.py`, `tests/test_catalog_*.py`, `tests/test_openapi_schema.py`, `tests/test_i18n_tools.py`, `engine/tests/test_stockouts.py`. I have not seen a CI result for this head. Green CI on PostgreSQL 16 is needed before merge: the constraint and migration tests are skipped on SQLite.

## Findings

### F1, Medium, BLOCKING: database expressions are still rounded silently
`backend/catalog/quantities.py:56` (the claim is at lines 4-5 and 35)

`get_db_prep_save` skips every value that has `as_sql`. So `Sale.objects.filter(...).update(quantity=F("quantity") * Decimal("1.5"))`, the same expression assigned to an instance and saved, `update(quantity=Value(Decimal("2.1255")))`, and an expression assigned to an object passed to `bulk_update` all reach PostgreSQL unchecked. A stored 0.001 times 1.5 is 0.0015 and is stored as 0.002 with no error: numeric(14,3) rounds before the CheckConstraint runs. The module says a value that does not fit is refused "on every write path". That breaks rule 3 and gives S2-05 and later jobs a false guarantee.
No production code does this today (searched: no `F()` or `bulk_update` on a quantity), and the API cannot reach it. That is why it is Medium and not High.

Required fix:
- Refuse expressions on a `QuantityField` write with a clear error, as `tenants.models._update_fk_values` does for foreign keys. Plain-value `bulk_update` must keep working: Django wraps it as `Cast(Case(When(..., then=Value(v, output_field=field))))`, and those `Value`s do pass through `get_db_prep_save`. `TenantQuerySet.update` is reached by `bulk_update` too, so a blanket refusal there would break it.
- Tests: `F()` arithmetic through `update()` and through `save()`, a bare `Value`, and `bulk_update` with each of `BAD_VALUES` plus one good value. `bulk_update` has no test at all today (`tests/test_decimal_quantities.py:191`).
- Correct the docstring for raw SQL: no constraint on a numeric(14,3) column can detect 2.1255 written by raw SQL, because it is already 2.126. State it as a known limit.

### F2, Medium, BLOCKING: the reverse guard can be bypassed by a concurrent write
`backend/catalog/migrations/_lossless_reverse.py:20-36`

The guard counts lossy rows holding only a read lock, and the later `ALTER COLUMN TYPE integer` takes the exclusive lock. If the application is still running during a rollback, a 2.5 committed between the two is rounded to 3 with no error, which is what the guard exists to prevent.

Required fix: on PostgreSQL, `LOCK TABLE ... IN ACCESS EXCLUSIVE MODE` on every listed table at the start of `check`, before counting (the migration is atomic, so the lock is held until the ALTER commits; quote the table names from `_meta.db_table`). Add a test that the lock is held when the count runs, or a two-connection race test.

### F3, Low, not blocking: "Nothing was changed" can be false
`backend/catalog/migrations/_lossless_reverse.py:35`

Each migration has its own transaction. Reversing catalog to 0004 first reverses and commits history 0002, then catalog 0005 may refuse. History is then integer while catalog is still decimal. No data is lost, but the message misleads an operator during a rollback, and the 0005 code would run against integer history columns. The last `refused(...)` in the migration test passes through this state without asserting it.
Fix: say that this migration changed nothing, that history may already be reversed, and that `migrate` restores it. Optionally have the history guard also check the catalog columns.

### F4, Low, not blocking: audit payloads are exact but not always in one form
`backend/audit/services.py:331`, `backend/catalog/models.py:132-133`

The snapshot serialises Decimals as strings, never floats, so values are exact. API-sent values are quantized by DRF ("2.500"). A value that does not come through DRF keeps its own form: a part created without `moq` is audited as "1" although the row and response say "1.000", and a service caller passing `Decimal("2.5")` is audited as "2.5". Comparing such a snapshot with one read from the database would show a change that did not happen.
Fix: normalise to 3 decimals when the instance is prepared, or refresh before the snapshot. Do it no later than S2-05, which writes through `create_record`. Test a create with defaults.

### F5, Info, for S2-05: the model accepts more spellings than the API
`backend/catalog/quantities.py:48`

`Decimal()` accepts "1e2", " 1 ", "1_000" and non-ASCII digits. None is rounded, but an ambiguous cell would be accepted if the import hands raw text to `create_record`. The import must apply the plain-decimal grammar itself, as the S2-21 recommendation says.

## Checked by reading, no finding
- Plain values through `save`, `bulk_create`, `update` and `bulk_update`: checked in `get_db_prep_save`. Float, boolean, NaN, Infinity, more than 3 decimals and more than 11 whole digits are refused.
- Constraints: `> 0` for sale, purchase, MOQ and pack size; `>= 0` for on hand; nonzero and bounded both ways for delta. The upper bound refuses NaN. All six columns are NOT NULL, so NULL is refused without the explicit NULL branch the recommendation mentioned.
- API: plain-digit grammar, JSON integers accepted, floats and booleans refused, over-scale refused before DRF quantizes, strings returned. PATCH keeps omitted quantities and re-validates the merged record; a change of scale only (2.5 to 2.500) records no event.
- Limit: 99999999999.999 is the correct maximum for numeric(14,3). The old report's 999999999999.999 has 15 digits and is correctly refused.
- Migration forwards: integers cast exactly; constraints are dropped before and added after the type change; history 0002 depends on catalog 0005. Both migrations are atomic.
- Migration backwards: the guard is the last operation, so it runs first. The historical models carry `base_manager_name = "objects"` but not the custom manager, so `_base_manager` is a plain manager and the guard counts every tenant's rows, as it must. It puts only counts in the error, no tenant data. The underscore file is ignored by the migration loader.
- Tenant harness: only payload values changed (integers became decimal strings, and the own-row update adds 1 as Decimal). No endpoint, assertion, exemption or cross-tenant case was removed.
- Tests: the removed cases either became valid input ("5") or are covered for all six fields in the new file. One small gap: no API case for a delta below the negative limit (-100000000000).
- `pack_label`: no truncation; singular only for exactly 1; the msgid and both translations changed together, and the new text is in both `.mo` files (byte equality with the `.po` not verified).
- Engine: float, boolean, NaN and Infinity are refused at construction; sums use Decimal at 28 digits, enough for these values. No Django import was added.
- `openapi.yaml`: all quantity fields are decimal strings with the 11.3 pattern, signed only for delta. As with `unit_cost`, it does not mention that a JSON integer is accepted.
- Dependencies and secrets: none added.

Out of scope, handled by other threads: `docs/design`, frontend copy, `docs/backlog.csv`, the workbook. The 3-decimal limit is the coordinator's default and the owner can still change it.

---

# Re-review at head 9fc754d (fixes in 57b4453, then a merge of origin/main), 2026-12-26

## Verdict: APPROVED, on condition that the full CI run on this head is green. F1 and F2 are closed. No blocking finding remains.

Checked by reading only, like the first review: I ran no test, migration or linter. The coordinator reports, and I did not verify: a full PostgreSQL 16 run on an intermediate version with 2,453 passed and 2 failed, both then fixed; 322 passed in the affected files; 205 passed in `test_decimal_quantities.py` on the final code; green CI on 19ff935; CI on 9fc754d still running. No complete green run exists yet for the final code, hence the condition. The merge after 57b4453 changed only files under `docs/`.

## First-review findings
- **F1, closed.** `F()` arithmetic, a bare `F()` and a bare `Value` are refused with TypeError on update, save and bulk_update, and `Value` on insert. In Django 5.2.20 the UPDATE and INSERT compilers both pass the resolved expression to `get_db_prep_save`, so both are covered. The `Value`s in the shape allowed for `bulk_update` carry the QuantityField and are resolved for saving, so each is still checked. Tests cover these paths, and plain-value `bulk_update` with good and bad values. The docstring states the raw SQL limit. R1 is a narrow leftover.
- **F2, closed.** The guard locks all listed tables in ACCESS EXCLUSIVE mode before the first count, and the atomic migration holds the locks until the ALTER commits. Table names are quoted. The test proves the locks are taken; that they come before the count is confirmed by reading, not by the test.
- **F3, closed.** "This migration was not reversed" is accurate. It does not tell the operator that history 0002 may already be reversed; put that in the rollback runbook.
- **F4, closed for this task; the rest may wait for S2-05.** The defaults now have the stored scale, with a test. Leaving other non-DRF writes is acceptable: the values are exact, only the text form differs, and the only production caller of `create_record` today is the API serializer. I agree with not using `pre_save` or widening the account gate's allowlist. Condition for S2-05: bring each quantity to 3 decimals before `create_record` (after refusing over-scale values, never by rounding), or refresh the row before the snapshot, and test that "2.5" in a file is audited as "2.500".
- **F5, carried to S2-05.** The import must apply the plain-decimal grammar itself.
- The missing API case for a delta below the range was added.

## New findings, neither blocking
### R1, Low: a hand-written Cast can still round
`backend/catalog/quantities.py:53-54`
The allowed shape does not check what a `Cast` casts to. `Cast(Value(Decimal("2.5"), output_field=QuantityField()), output_field=IntegerField())` is accepted and PostgreSQL rounds it. It has to be written on purpose; `bulk_update` never builds it and no code does.
Fix: accept a `Cast` only when its own output field is a QuantityField, and add this case to the refusal test.

### R2, Low: `get_placeholder` is redundant and slows bulk inserts
`backend/catalog/quantities.py:92` and `99-103`
The two comments say an UPDATE expression reaches the field only through `get_placeholder`. In the installed Django 5.2.20, `SQLUpdateCompiler.as_sql` calls `get_db_prep_save` first, for expressions too, so that check already refuses them. Defining `get_placeholder` also makes Django's PostgreSQL insert compiler skip its UNNEST form for multi-row inserts, which `bulk_create` in S2-05 would use. This is performance, not safety.
Fix: remove `get_placeholder`, correct the comment and keep the tests, which must still pass. Do it here or in S2-05.

## Owner decisions
The coordinator reports that the owner approved the designs in PR 40, shown with 3 decimals and with fractions for every unit. I did not verify that: PR 40 is not in this branch, and `docs/design/open-questions.md` Q19 here still says precision and fractions are undecided. This does not affect the verdict. The owner's own approval should be the record, and Q19 should be updated by its owning thread.

---

# Re-check at head 517b686 (diff 9fc754d..517b686), 2026-12-26

## Verdict: APPROVED, on condition that the full CI run on this head is green. No finding remains open for S2-29.

Checked by reading only; I ran nothing. The coordinator reports, not verified by me: 323 passed on PostgreSQL 16 in `test_decimal_quantities.py` and `test_membership_ban.py`, mypy and ruff clean, full CI still running.

- **R1, closed.** A `Cast` is accepted only when its own output field is a QuantityField and everything inside it is accepted. This also holds for a `Cast` nested in a `bulk_update` Case. The cast-to-integer example is in the refusal test for update, save, bulk_update and insert. The outer cast that Django builds for plain-value `bulk_update` uses the QuantityField itself, so it still works.
- **R2, closed.** `get_placeholder` and its comment are gone, and nothing else refers to it. `get_db_prep_save` still refuses expressions on both UPDATE and INSERT. Multi-row inserts on PostgreSQL can use UNNEST again; each value is checked before it goes into the array, and Django casts to plain `numeric[]`, so no check is lost.
- The diff touches only `quantities.py`, its test file and this report. No test was removed or weakened.

Carried to S2-05, as recorded above: the rest of F4 (one audit form for non-DRF writes) and F5 (strict grammar for imported text).
