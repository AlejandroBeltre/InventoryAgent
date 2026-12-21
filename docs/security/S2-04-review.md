# S2-04 security review: API for sales, purchases, stock counts, adjustments and stockout periods

PR #30, branch `task/S2-04-history-api` (commit 8da6601). Reviewer: security agent. Reviewed as Security-critical (second set of tenant-data endpoints, harness registrations, a new write path through `history.services`).

## Verdict: APPROVED (not blocked), with one merge instruction and Low findings

I found no way to read, write or detect another tenant's data, no permission bypass, no audit gap and no 500. The S2-03 lessons were applied correctly. No Critical, High or Medium finding. The Low items below can be fixed in this PR or in a follow-up; none gates the merge. One thing must be done at merge time (M1).

## What I ran

Scratch worktree of the PR head, with `origin/main` (PR #28, strict JSON parser) merged in; SQLite and a throwaway `postgres:16-alpine` container (`secrev-s204-pg`, port 55474; removed afterwards, with the worktrees; no repo file touched except this report).

| Check | Result |
|---|---|
| Merged tree (PR + main), full suite SQLite | 2008 passed, 28 skipped |
| Merged tree, full suite on Postgres 16 | 2032 passed, 4 skipped |
| Role by method matrix: 4 roles x 10 routes x GET, HEAD, OPTIONS, POST, PUT, PATCH, DELETE, TRACE, plus `X-HTTP-Method-Override: DELETE` on POST | Admin and buyer write; approver and viewer 403 on every write and unknown verb; DELETE 405 for admin and buyer, 403 for approver and viewer; no override effect |
| Tenant A admin against tenant B ids, every resource, GET, HEAD, OPTIONS, PUT, PATCH, DELETE | Byte-identical to a missing id (status and body), zero differences |
| Foreign vs missing `item`, `location`, `supplier`, `supplier_part` in POST, PUT, PATCH bodies (all resources) | Byte-identical 400, zero differences; B counts unchanged |
| Filters `item=`, `location=`, `supplier=<B id>`, `search=<B text>` on all lists; ordering by `tenant`, `item__tenant`, other resources' fields, `;`, `note` | Count 0 or 400; no ORM name reaches `order_by` |
| Type confusion: 10 resources fields x 36 hostile values (ints, floats, 3.0, bools, null, arrays, objects, 10**40, numeric strings, fullwidth and Arabic digits, exponent, control and bidi characters, empty, space, datetimes, offsets, other date formats, year 0, 1899, 9999, 2025-02-29, month 13, week and ordinal dates, `+` year) | Zero 500s. Only legitimate values were accepted (see "Accepted values" below) |
| Location rule, 14 create cases and 9 PATCH/PUT cases | Exactly as specified (table below) |
| Single-field PATCH rules: received before ordered (both directions), supplier or item changed against a stored part, part nulled then item changed, part set back (mismatch), stockout end before start and start after end, on_hand -1, delta 0, reason case, note 501, note with NUL | All refused with a field code, one audit event only per real change, none per refusal |
| Moving a record onto an existing (item, location, date) key | Refused `unique` both ways |
| Two real threads on Postgres: create the same stock count; move two counts onto the same key | One 201 or 200, the other 400 `unique`; one row, one event |
| Strict JSON parser on history routes (after merging main): `[`x100000, duplicate keys, NaN, 3 MB body | 400 `json_too_deep`, 400 `invalid_json`, 400 `invalid_json`, 413 `body_too_large`. No conflict with this PR |
| Query counts | 6 queries per list for every resource, constant with 1 or 32+ rows and with `ordering=-item_sku` (no N+1) |
| Harness mutations | See section "Harness" |

Accepted values (all legitimate): a leap day, integers for quantity and money, `"3"` and `"20250102"` as decimal strings (valid digits), null for nullable fields, text-like strings in `note` (it is free text, including `"2025-02-29"`), `use_default_location: false` together with a location. Everything else in the matrix was refused.

### Location rule (FR-B5)

| Body | Result |
|---|---|
| neither | 400 `location_required` |
| `use_default_location: true` | 201 with the default |
| `1`, `"true"`, `null` | 400 (exact boolean only) |
| `false` alone | 400 `location_required` |
| location and `true` | 400 `location_conflict` |
| `location: null`, `""` | 400 |
| foreign tenant's location, alone or with `true` | 400 `does_not_exist` (same as missing) |
| own non-default location; own location with `false` | 201 |
| tenant with no default, `true` | 400 `no_default_location`; explicit location 201 |
| PATCH omitting location | 200, keeps it |
| PATCH `use_default_location` true or false | 400 `create_only` |
| PATCH location null / foreign | 400 |
| PUT without location, or with `use_default_location` | 400 |

## Update path ordering (save, then `validate_record` in a savepoint)

I scrutinised it and found no defect.

- The view locks the row (`select_for_update(of=("self",))`) before the serializer runs, and the audit event is written only after `serializer.save()` returns, so a model-rule failure rolls back the save and no event exists (verified: events +0 on every refusal, SQLite and Postgres).
- The rules `validate_record` re-checks after the save (field validators, `clean()`, uniqueness, check constraints, supplier part against supplier and item) read only this row and the immutable supplier part, so there is no rule that depends on a row another request can change between save and validation, except uniqueness, which the database constraint settles; the race tests above confirm a clean 400.
- `_save` (catalog) re-validates after an `IntegrityError` and re-raises the original error if the fresh validation passes. For history, every race-dependent constraint (the stock count and stockout period unique keys) has a serializer check, so the fallback converts the duplicate to 400, and any other `IntegrityError` still surfaces as a 500. It cannot mask a different error, with one caveat: the fresh serializer does not run the model-level `validate_record`; this is harmless today because there is no other race-dependent constraint (see L5 for future models).
- Error messages come from the caller's own tenant rows only (model uniqueness runs through the scoped manager); no existence leak.
- `validate_record` filling the tenant before `full_clean`: I checked every call site. It is the only caller of `full_clean` outside tests; the S2-03 serializers do not use `full_clean` (they check uniqueness explicitly and the database constraints back them), so the same flaw does not exist there. For S2-05 the rule stands: every model validation call must go through `validate_record`.

## `source` field on the stock count serializer

A declared serializer field named `source` is removed from the class attributes by DRF's metaclass and kept only in the field registry; it does not shadow the serializer's own `Field.source` (a different, per-instance attribute). Verified: responses and OPTIONS include `source`, `count` and `system` are the only accepted values, other values and non-strings are 400. No leak, no mapping break. The `type: ignore` is benign.

## Harness (task 6)

- Ten registrations: all lists have `page_size_param` and `max_page_size`; all ten have `foreign_fk_payload` and `missing_fk_payload` (no `no_foreign_keys_reason` used); seeds create a fresh item and location per row, so the world stays under the page-boundary limit; markers are the item name embedded in every response; details have `deletable=False` with a written reason. The per-method pin test now covers the `history:` routes (`seen == 10`, no AllowAny or IsAuthenticated); the skip in `test_auth_tenant_context.py` is only for the namespace, and the pin lives in `test_history_api.py`. Nothing weakened.
- Mutations (each applied alone to a clean copy):

| Mutation | Outcome |
|---|---|
| Threshold leak (`all_count > page_size`) on the sales list | FAILS at `page_size=9` ("differential leak") |
| Same on the purchases list | FAILS at `page_size=6` |
| Related queryset switched to `all_tenants()` | FAILS ("another tenant's related id answers differently ... reveals which ids exist") |
| `foreign_fk_payload` and `missing_fk_payload` dropped for sale | FAILS at registration (names the FK fields) |
| Leak plus `page_size_param` omitted on the sales list | FAILS ("paginated list registered without page_size_param") |

## Findings

### M1 (merge instruction, not a defect): merging main conflicts in the binary `.mo` files

Merging `origin/main` conflicts in `backend/locale/{en,es}/LC_MESSAGES/django.mo` (the `.po` files merge cleanly). Resolve by taking either side and running `python -m tests.i18n_tools` to recompile both catalogues from the merged `.po`; the staleness test then passes. I did exactly this and the merged tree passed 2008 (SQLite) and 2032 (Postgres) tests. The builder has not applied main; this must be done before merge.

### L1 (Low): date-range filters cannot use an index when no item filter is given

`history/views.py` (all five viewsets), `history/models.py` indexes. All indexes start with `(tenant, item, location, <date>)`. On Postgres a list filtered by `date_from`/`date_to` only (and ordered by date, id) does a sequential scan of the table with a sort (EXPLAIN on 40,800 rows: `Seq Scan ... Filter: date >= ... AND tenant_id = ...`, then `Sort`); with item and location the item index was chosen at this size, and the series index becomes the winner as tables grow. Not a security issue, a scale risk (a tenant with millions of sales listing a month). Fix before real data volumes (S2-05): add `(tenant, date, id)` style indexes, or require an item filter on lists above a size. No change needed now.

### L2 (Low): history rows can be re-attributed by PATCH (item, location, supplier, supplier_part are mutable)

Unlike `SupplierPart` (S2-03), the history serializers let an update move a record to another item or location (the uniqueness and purchase consistency rules are rechecked on the merged values, verified above). Not an isolation or integrity problem, and each change is audited with old and new ids. It does let a buyer rewrite which item a sale or count belongs to after forecasts have been computed. Recommendation: keep as built (corrections are a real need), and have S2-06 and later engine runs record the data version they used, so a later correction is visible against an old forecast. Owner awareness only.

### L3 (Low): `received_date` can be before today's data window, and futures are allowed for facts

Not a defect: a sale, count or adjustment dated up to 365 days in the future is accepted (decision 3 below).

### L4 (Info): audit payload margin for notes

A note of 500 astral-plane characters changed to another such note produces an update event of about 12.1 KB of the 16 KB cap (verified: 200, one event). If the note limit is ever raised above roughly 650 characters, an update with a worst-case note would fail with a 500. Keep the 500 cap, or have the audit helper truncate or refuse before the write.

### L5 (Info): the race fallback does not run the model layer

See "Update path ordering". If a later model gains a race-dependent rule that only `validate_record` enforces, the fallback would re-raise the `IntegrityError` as a 500 (loud, not silent). Keep a serializer-level check next to every database unique constraint.

### L6 (Info): stale text and invisible characters

`history/serializers.py` module docstring still mentions the dropped `update_record`. The S2-03 note on zero-width characters (U+200B, U+200D) applies to `note` too (accepted). No action here.

## Audit (rule 5): satisfied

One `<model>.created` or `.updated` event per successful mutation, in the same transaction; updates carry diffs of changed fields only; none for refusals (every refusal above) or for a no-op PATCH; the audit-failure rollback tests exist. Worst-case payloads are within the cap (L4).

## i18n (rule 7): satisfied

16 new strings in both catalogues; `history/*.py` added to the catalogue scan; `.mo` matches `.po` on the PR head (CI) and after my recompile on the merged tree (M1).

## Strict JSON parser (PR #28)

Compatible: all history routes return the parser's codes for hostile bodies; no history code depends on duplicate keys or NaN. No conflict besides M1.

## Decisions for the human (recommendations, not choices)

1. Deleting history rows (design Q14): option (a), never, for the MVP. A deleted sale or count silently changes forecasts and cannot be reconstructed; corrections by update plus a `StockAdjustment` leave a trail. If delete becomes necessary: (b) hard delete by admin only, audited with the full snapshot, and never (d) soft delete (every query would need the flag, a new tenant-isolation risk). Not (c).
2. Buyer edit rights on all five resources: keep. It matches the role matrix (EDIT_DATA for admin and buyer), every change is audited with old and new values, and approval separation (creator and editors cannot approve) is a separate control. Revisit only if the owner wants admin-only stock adjustments.
3. Date window (1900-01-01 to today + 365 days): narrow it. Recommend: sales, stock counts, adjustments and stockout start dates not later than today plus 1 day (facts that already happened); purchase `received_date` and stockout `end_date` up to today + 365; lower bound 2000-01-01 unless the owner expects older imports. This is the cheapest guard against typos (year 2205 is already refused, year 2062 is not).
4. Stockout `date_from`/`date_to` filter the start date: change to overlap semantics. A period that began before the range and still runs inside it is stockout data the engine and the screen must see; filtering on start silently drops it (rule 3). Keep the parameter names; document the semantics.
5. Whole-unit quantities (pre-existing): keep for the MVP, but decide before S2-05 (import templates fix the column format). Changing later means a migration and decimal strings in the API (the existing `ExactDecimalField` already supports that).

Also for the human, from S2-03 and still open: OpenAPI (S2-03b, `drf-spectacular`).

## Items for later tasks

- S2-05 (import): reuse `create_record`, `validate_record`, `resolve_location` and `history.validation`; validate each row with `validate_record` before `bulk_create`; a serializer-level uniqueness check is not available in bulk, so rely on the database constraint and catch `IntegrityError` per batch loudly; do not use `bulk_update` on foreign keys. L1 indexes.
- Harness: R-H1 and H3 and H4 from S2-03 (explicit `unpaginated_reason`, `>=` boundary meta-test, results-versus-count control) are still open and now matter for lists that do not use `CatalogPagination`.
- Engine tasks (S2-06 onward): record the data version used by each run (L2).
