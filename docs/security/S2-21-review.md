# S2-21 security review: units of measure, net content, supplier part pack unit, inactive references

PR #32, branch `task/S2-21-units-of-measure`, head 3852604 (includes the owner decisions of 2026-12-23).
Reviewer: security agent. Method: code read, probes on SQLite and a throwaway PostgreSQL 16, harness mutation tests in scratch copies. No repo file was changed.

## Verdict: APPROVED WITH CONDITIONS (no security defect blocks the merge; F1 and F2 should be fixed in this PR)

No cross-tenant leak, audit gap, approval-integrity impact or unsafe migration was found. F1 (i18n tool, user-visible blank text) and F2 (lock comment and lock strength) are cheap and sit in a reviewed gate, so I ask for them before merge. The rest is Low or a human decision. The owning agent fixes, then I re-review F1 and F2.

## Findings

### F1 (Medium, fix before merge): `tests/i18n_tools.py` compiles an untranslated plural entry as a blank translation
Files: `backend/tests/i18n_tools.py` (`parse_po`, `compile_mo`), completeness test in `backend/tests/test_auth_settings_and_i18n.py`.
A plural entry with empty `msgstr[0]` and `msgstr[1]` is stored as `"\0"`, which is truthy, so it is compiled and counted as translated. At run time `ngettext(s, p, n)` returns an EMPTY STRING (blank label in the UI instead of the English fallback) and no test notices. With only `msgstr[0]` empty, `ngettext(..., 1)` is also `''`. Reproduced.
Required fix: skip a plural entry whose forms are all empty (as `msgfmt` does), refuse a partly empty one loudly, and make the completeness test check every form.
Current catalogues are fine: I compared the compiled dictionaries of main and the branch (es and en). The only change to old entries is the removed `in_use` message and the new `Plural-Forms` header; 52 entries were added per language, none empty; plural selection is correct (es `bolsas, bolsa, bolsas, bolsas` for 0, 1, 2, 1000).

### F2 (Low to Medium, fix before merge): FOR UPDATE row locks, and a wrong lock-order comment in the gate
Files: `backend/history/services.py` `check_purchase_references`, `backend/catalog/services.py` `check_part_parents_active`, `backend/tests/test_lock_order.py` lines 98 to 104.
1. Order. The code locks supplier part, then item, then supplier (purchases); item, then supplier (part create and reactivation, where a part update already holds its own part row via `get_object(for_update=True)`). That is one global order and I found no cycle: item deactivate and supplier deactivate hold a single row; part PATCH holds part, item, supplier; purchase holds part, item, supplier; part create holds item, supplier (the new part row cannot be held by anyone). The allowlist comment says "locks its item, then its supplier part", the opposite order, so the next developer is misled. Required fix: correct the comment, and add a short catalog section to `accounts/locking.py` (or a sibling doc) stating the order part, item, supplier.
2. Strength. `select_for_update(of=("self",))` is FOR UPDATE. Any transaction that inserts a child of that item or supplier (sale, stock record, adjustment, purchase, supplier part) takes FOR KEY SHARE on it, which FOR UPDATE conflicts with, so each check blocks unrelated history inserts for the same item until commit. No deadlock follows, but it is the trap S2-20 documented for the user row. Required fix: `select_for_update(of=("self",), no_key=True)` at both new sites (the deactivation UPDATE of a non-key column takes FOR NO KEY UPDATE itself, so the race still serialises), and extend the two race tests to show a plain child insert is not blocked.
3. The allowlist edit is legitimate (the gate asks for a reviewed change; counts 3 and 2 match the code; the `of=` exception is limited to three named files and the exact value `('self',)`, so the gate was not weakened for other files). The gate counts locks per file and cannot see order; that is a known limit.
Both PostgreSQL race tests pass on a real database.

### F3 (Medium, human decision): `stock_unit` and net content stay editable after history exists
Files: `backend/catalog/serializers.py` (`ItemSerializer`, `UnitCodeField`), no guard.
Changing an item from `bag` to `kg` reinterprets every sale, purchase and stock record already stored for it and rewrites every pack label, with no conversion and no warning. Audit records the edit, but the history numbers become wrong for the forecast. Data integrity, not a tenant leak. Options (the SOW does not decide):
A. Allow the edit (today).
B. Refuse a change of `stock_unit` once the item has any history row, supplier part or purchase (400, for example `unit_locked`); the owner creates a new item. Net content stays editable (descriptive).
C. Allow it only with an explicit confirm field and an audit note.
Recommendation: B for `stock_unit`, A for net content.

### F4 (Low, follow-up task): further `i18n_tools` gaps
No check that the number of `msgstr[N]` forms equals `nplurals`; the placeholder test concatenates forms, so a placeholder missing from one form can pass; `#, fuzzy` entries compile as real translations; duplicate msgids keep the last silently; a plural entry without any `msgstr[...]` merges into the next entry's msgid. `msgfmt --check` refuses these. The singular forms pre-date this PR; the plural forms are new.

### F5 (informational): a purchase naming an inactive part that does not match its item or supplier gets the older consistency error
When the part is consistent and inactive, the code is `supplier_part_inactive` (tested). When the part also does not belong to the chosen item or supplier, the older "must belong to the selected supplier and item" error is returned first. Both refuse and store nothing. The frontend must map both.

### F6 (informational): `GET /api/units/` sends no `Cache-Control`
Public, tenant-independent data with `Vary: Accept-Language, Cookie` and `Content-Language`. No leak. Optional `Cache-Control: private, max-age=3600`.

## Verified, no finding

Tenant isolation and existence leaks
- A foreign inactive item, supplier or supplier part gives the same body, byte for byte, as a nonexistent id (`does_not_exist`), for purchase create (item, supplier, part) and part create (item). `item_inactive`, `supplier_inactive` and `supplier_part_inactive` appear only for the caller's own rows.
- Harness mutations, all detected: a count leaked at the items-list page boundary (differential leak); the part serializer's related queryset switched to `all_tenants()` (TenantMismatch, clean-denial failure); the FK payloads of the supplier-part list dropped (registry ValueError). `/api/units/` is allowlisted with a written reason and pinned by `tests/test_catalog_units.py`.

Inactive-reference rules (owner decisions 1 and 2)
- Purchase create: inactive item gives 400 `item_inactive`; inactive supplier gives `supplier_inactive` (including a part whose supplier is inactive); inactive part gives `supplier_part_inactive`. Every refusal stored no row and wrote no AuditEvent.
- Purchase edit: PATCH of quantity with all references inactive gives 200 and one event; PUT and PATCH re-sending the same ids give 200; moving to an inactive item or supplier gives 400; clearing the part gives 200.
- Supplier part create on an inactive item or supplier: 400, no row, no event (also with `is_active` false in the body). Editing cost on an inactive item's part: 200. Reactivating a part whose item or supplier is inactive: 400 on `is_active` for PATCH and PUT. Deactivating: 200.
- Viewer and approver cannot write purchases (403).
- The reactivation rule was derived by the builder, not stated by the owner. I judge it consistent with decision 1 (without it reactivation bypasses the rule) and safe (it only refuses). The owner should confirm it (D4).

Units, net content, pack unit
- Strict unit field: exact lowercase codes only. Refused: `KG`, `Kg`, surrounding spaces or newline, Kelvin sign and Cyrillic lookalikes, ints, bools, null, arrays, objects; the error does not echo the input.
- Net content both or neither, in the serializer (400 `net_content_incomplete`, judged on merged values so PATCH cannot half-set it), in `clean()` and in the database. Boundaries correct (0, negatives, 0.0001 refused; 0.001 and 999999999.999 accepted; 9999999999.999 refused); exponent, plus sign, spaces, `1.`, comma, floats, bool, empty string, fullwidth digits and `-0` refused.
- PostgreSQL constraints tested by raw SQL: quantity without unit, unit without quantity, 0, negative, 0.0004, packaging unit, `KG` and empty unit are refused by `item_net_content_both_or_neither`; `item_stock_unit_valid` refuses `Bag`, empty and NULL; `supplierpart_pack_unit_packaging` refuses `kg`.
- Removed fields (`unit_of_measure`, `pack_size`) and `tenant` in a body give `unknown_field`; ordering by removed fields gives 400; the `stock_unit` filter is strict.
- DELETE of a supplier part: 405 for admin and buyer, 403 for approver and viewer. Deactivate and reactivate write one `supplierpart.updated` event; a no-op writes none.
- `GET /api/units/`: 19 units; 401 anonymous; 403 for no membership, superuser and inactive member; 405 for writes; same body for two tenants; hostile `Accept-Language` values harmless; Spanish and English names, plurals and abbreviations correct.
- Labels render correctly in both languages for 1, 2, 1000 and 2147483647, decimals without exponent or trailing zeros. `pack_label` uses `%d` (relevant to D1).
- No remaining use of `Item.pack_size` or `unit_of_measure` in engine or frontend code; only docs and older reviews mention them.
- N+1: not re-measured on this head; the earlier history lists were constant at 6 queries. Not a security issue.

Migrations on real PostgreSQL 16 with seeded rows (two tenants, items `Bolsa`, `KG`, `lbs`, `ea`, `Caja`, `Unidades`, `fl oz`, `Litros`, one supplier part)
- With `' kg'` (leading space), `'yardas'` and `''` added, 0003 aborts with one RuntimeError listing all three and "Nothing was changed".
- Without them, 0003 and 0004 apply and every word maps correctly (`KG` to `kg`, `lbs` to `lb`, `Bolsa` to `bag`, `Caja` to `box`, `Unidades` and `ea` to `unit`, `fl oz` to `fl_oz`, `Litros` to `l`); the existing part gets `pack_unit='pack'` and `is_active=true`; the 3 items with `pack_size != 1` are reported on stderr and the values dropped, as documented.
- Reverse to 0002 and forward again works (the 0003 reverse is a no-op, so original words are not restored; stated and acceptable). `makemigrations --check` is clean.

## Decisions for the human (I do not choose)

D1. Decimal quantities. The owner chose decimals for ALL quantities; this needs its own task (recommendation below). Not required for this PR: net content is already Decimal(12,3); history quantities are integers, so countable units work, but kg or lb stock in fractions cannot be recorded until the task lands.
D2. No unit conversion. This PR stores units and never converts. Options: keep it so for the MVP, or add a tenant-scoped, audited conversion table later. Recommendation: no conversion, plus F3 option B so mixed units cannot appear in one item's history.
D3. Unit list (19 codes in code, not a tenant table). Adding one is a code change, a migration (the DB constraint holds the list) and two catalogue entries. Recommendation: accept.
D4. Inactive references refused (owner decision, implemented, verified). Open: confirm the derived reactivation rule.
D5. F3 (unit change after history).

## Recommendation for the separate decimal-quantities task

Scope: every integer quantity today: sale, purchase, stock record, stock adjustment (`delta`, signed), stockout period, supplier part `moq` and `pack_size`, and the engine inputs and outputs.
- Type: one shared `DecimalField(max_digits=14, decimal_places=3)` for all quantities (the same thousandth as net content). Never float in storage or in the API.
- Constraints in the database and the serializer: sales and purchases `> 0`, stock records `>= 0`, adjustment `delta != 0`, MOQ and pack size `> 0`, with explicit NULL branches as in the net-content constraint.
- API grammar: the strict decimal-string grammar of `unit_cost` and net content (digits, one dot, at most 3 decimals; no exponent, plus sign, spaces, comma or fullwidth digits); accept a JSON integer; refuse JSON floats and booleans. Return strings, never floats, so JavaScript does not round them. More than 3 decimals is refused loudly, never rounded (rule 3).
- Countable units: whether a fraction is allowed for `unit`, `dozen`, `bag`, `box`, `bottle`, `can`, `pallet` and the like (half a pallet is real, 2.5 bottles is not) is a decision the SOW does not make. Options: allow everywhere, or require whole numbers for count and packaging units (a validation reading the item's stock unit, a warning in import). Human decides.
- Migration: `ALTER COLUMN TYPE numeric(14,3)` casts integers exactly; drop and re-add check constraints in the same migration; the reverse must refuse loudly if any value is not whole. It rewrites the table, which is acceptable at MVP volume; say so in the PR.
- Import (S2-05): parse with `Decimal` only; require an explicit decimal-separator choice per file or reject ambiguous cells (`1.234,5` versus `1,234.5`); refuse exponent, `NaN`, `Infinity` and more than 3 decimals; report row and column; go through `create_record` so the inactive-reference checks apply.
- Engine: StatsForecast uses floats. Convert Decimal to float only at the engine boundary; convert back with an explicit quantize and a stated rounding mode; round up to MOQ and pack multiples with Decimal arithmetic (`ceil(q / pack) * pack`), never float. Thin data still yields INSUFFICIENT_DATA. Tests: 0.001 and 999999999999.999 round-trip unchanged; sums of many 3-decimal values stay exact.
- Audit: the snapshot helper must serialise Decimals as strings; test that a decimal edit's audit payload round-trips exactly.
- Labels and harness: `pack_label` uses `%d`, which would silently truncate 2.5 to 2; render through `format_quantity` with a plural rule for fractions in both languages. Harness payload builders send integers today and need decimal cases. The frontend must send and show strings.
- Security tests: negative, zero, over-scale, exponent and float payloads on every quantity field; the same values by raw SQL against the constraints; PATCH merge semantics where a quantity is involved.

## Test runs
- Probes, harness mutations: SQLite scratch copies.
- Migrations, raw-SQL constraints and the two lock race tests: PostgreSQL 16 throwaway container (removed after the review). Both race tests pass.
- Full suite on PostgreSQL: see the line below.

Full suite on PostgreSQL, local: I stopped it by hand after 613 passed and 0 failed or errored (the cross-tenant harness is very slow on a Docker Postgres on Windows, minutes per endpoint), having covered auth, audit, the whole catalog API and the first harness endpoints. I did not run the rest locally. GitHub CI on the same head 3852604 is green for backend (ruff, mypy, pytest on Postgres 16, 8m13s), engine and frontend; that is the full-suite evidence. Re-run needed after the F1 and F2 fixes (CI will do it).


---

# Re-review at head a9e1fcd (after F1, F2, F4 fixes and the merge of main with S2-25)

## Verdict: APPROVED. No finding remains open for S2-21. Nothing blocks the merge.

F3 is closed by the owner (option A, stock_unit stays editable); no code change was asked and none was made.

## F1, closed
`backend/tests/i18n_tools.py` now treats an all-empty plural entry as untranslated (value `""`, left out of the `.mo`), refuses a partly empty one with `PoError`, and `compile_mo` itself refuses a value with an empty form. Verified by running the tool on crafted catalogues: all-empty plural gives no entry (ngettext falls back to English); one empty form of two gives PoError. `is_translated` checks every form and is used by the completeness tests.
Compiled es and en catalogues: 135 entries each, none blank; `bag` gives `bolsas, bolsa, bolsas` and `bags, bag, bags` for 0, 1, 2. Against main, no existing translation changed; the only removed key is the deleted `in_use` message. The committed `.mo` is byte-identical to `compile_mo(parse_po(.po))`.

## F4, closed
Verified by probes: forms count must equal `nplurals` (1 or 3 forms with nplurals=2 refused); a plural entry without a Plural-Forms header is refused; `#, fuzzy` (also `#, fuzzy, python-format`) entries are skipped like msgfmt and the next entry still compiles; a duplicate msgid, an entry without msgstr (no more merge into the next msgid) and `msgstr[N]` on a singular entry are refused. Placeholders are checked per form, with the documented leniency that form 0 of a plural may omit one but not add one. New `tests/test_i18n_tools.py` (16 tests) passes.

## F2, closed
- Both services now lock with `select_for_update(no_key=True, of=("self",))` at all five sites (3 in `history/services.py`, 2 in `catalog/services.py`). The order part, item, supplier is documented in `accounts/locking.py` and the wrong comment in `tests/test_lock_order.py` is corrected.
- The docstring rewording did not hide a lock from the gate: the gate counts real `select_for_update` attribute uses in the syntax tree (3 and 2, confirmed by grep), and the reworded docstrings only stop prose from matching the raw-lock regex. No raw SQL lock was added.
- Remaining caveat, pre-existing and not a regression: the catalog views' `get_object(for_update=True)` (item, supplier, part PATCH) still takes plain FOR UPDATE. It conflicts with child inserts of that row for the length of one catalog edit. No cycle (it takes one row, or part then the services' no-key locks). Optional later change, not required.
- On a throwaway postgres:16-alpine both race tests pass. Mutation check: putting plain FOR UPDATE back in both services makes both race tests FAIL, so the child-insert assertion really guards the lock strength.

## Merge of S2-25 into the branch: no behaviour change, no new exposure
- `UnitSerializer` and `UnitListSerializer` are used only in `@extend_schema(responses={200: UnitListSerializer})` on `UnitListView.get`. The view still builds its dicts by hand; the serializers never run at request time.
- `UnitCodeFieldSchema` and the `parse_unit_param` enum branch in `core/openapi.py` only describe the schema (closed enum of the 19 codes); `ChoiceParser` in `history/filters.py` is a frozen dataclass with the same `__call__` and the same error as the former closure, so filter behaviour is unchanged (history tests pass).
- Removal of the DestroyMixin/409 special case in `core/openapi.py` matches the removed DELETE route; the regenerated `openapi.yaml` removes the `delete` operations and adds only `/api/units/` (the one new path) plus the "No delete: deactivate with PATCH" text. No new endpoint, no secret, no tenant data, no example values. The schema drift test passes.

## Runs on a9e1fcd
Local: `test_i18n_tools`, `test_auth_settings_and_i18n`, `test_lock_order`, `test_openapi_schema`, `test_catalog_units`: 118 passed, 1 skipped (the skip is the Postgres-only test on SQLite; it ran on Postgres in the next run). The two race tests on Postgres 16: both pass. GitHub CI is green on this head (per the coordinator). The throwaway container and scratch worktrees were removed.
