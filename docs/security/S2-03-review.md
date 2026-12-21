# S2-03 security review: API for items, suppliers, supplier parts (and read-only locations)

PR #27, branch `task/S2-03-catalog-api` (head 263358e). Reviewer: security agent.
Scope: `backend/catalog/*` (views, serializers, filters, pagination, api_errors, urls), `backend/tests/harness/*`, the new meta-tests, the changed pinned-permission test, `.po` and `.mo` files. Backlog level is Standard; reviewed as Security-critical because these are the first tenant-data endpoints and the PR changes the cross-tenant harness.

## Verdict: APPROVED WITH CONDITIONS (not blocked on tenant isolation, audit or authorisation)

I found no way to read, write or detect another tenant's data through any route or method, and no audit gap. The two S2-13 gates (F1, F2) are really closed for the leak classes they named. What I did find:

- Two harness gaps that let a FUTURE endpoint pass the gate vacuously (H1, H2). They do not affect S2-03's own routes, but the harness is the gate for every later endpoint (S2-04 onward), so H1 and H2 must be fixed before the next list endpoint that paginates or takes a foreign key is registered. I recommend doing it in this PR (small), but I do not make the merge of S2-03 conditional on it if the human prefers a follow-up task opened now. This is the one place where I leave the call to the human; see "Decisions".
- Strict-validation gaps (V1, V2, V3) that contradict the PR's own claim "nothing is silently corrected" (CLAUDE.md rule 3). Not security-exploitable, but the claim in the PR body and the docstrings is false as written. Fix in this PR or correct the claim.
- One global 500 (P1, deeply nested JSON), not specific to this PR, reachable on every JSON endpoint. Separate task.
- OpenAPI schema not delivered: the backlog Done-when is not met. Recommendation below. This is a scrum-master and human matter, not a security block.

Nothing in the code is a Critical or High finding. Required fixes below are Medium or lower.

## What I ran

Scratch worktree of the PR head, SQLite and a throwaway `postgres:16-alpine` container (`secrev-s203-pg`, port 55470; removed afterwards, along with the worktree; no repo file touched except this report).

| Check | Result |
|---|---|
| Full backend suite on Postgres 16 | 1297 passed, 4 skipped (matches the PR comment) |
| Cross-tenant, harness meta, catalog API tests on SQLite | 218 passed |
| Role by method matrix: 4 roles x 8 routes x GET, HEAD, OPTIONS, POST, PUT, PATCH, DELETE, TRACE, FOO | Reads (incl. HEAD, OPTIONS) 200 for all roles; writes and unknown methods 403 for approver and viewer, 405 or 2xx/400 for admin and buyer. No role can write that should not. |
| Method override headers (`X-HTTP-Method-Override`, `X-Method-Override`, `X-HTTP-Method`, `?_method=`) as viewer | No effect (403 or ignored, `_method` gives 400 unknown_parameter) |
| Tenant A admin against tenant B ids, all methods, all three resources | Every response is byte-identical to the response for a nonexistent id (404, or 405 for DELETE on items and suppliers). B rows unchanged. |
| OPTIONS on a foreign id vs a missing id | Identical |
| Foreign id vs missing id in body (`supplier`, `item`) on POST, PUT, PATCH | Identical 400 `does_not_exist`, id not echoed; nothing created |
| `supplier=<B id>`, `item=<B id>`, `search=<B text>` on all lists | 200 with `count` 0 |
| Ordering and filter injection (`tenant`, `tenant__name`, `item__tenant`, `;drop`, NUL, double minus, 4 terms) | All 400 `invalid_ordering` or `unknown_parameter`; whitelist map, no ORM names reach `order_by` |
| Search: `%`, `_`, quote injection, NUL, 101 chars, 6 terms, invalid UTF-8 | 200 empty or 400, never 500, on SQLite and Postgres |
| `page` 0, -1, text, `1e3`, Arabic digit, 9 and 10 digits, repeated; `page_size` 0, 101, 1.5, hex, spaces | All 400 with codes `invalid_page` or `invalid_page_size` |
| Audit: create, update, no-op PATCH, no-op PUT, duplicate sku, deactivate, in_use delete, astral-plane 100+200+20 character item create and full rewrite | One event per real mutation, same transaction, diff-only payload for updates, no secrets; refused delete leaves event count unchanged (SQLite and Postgres); worst-case payloads are far below the 16 KB cap |
| ES responses for 26 error kinds | All Spanish except DRF's own `JSON parse error - ...` text (see I3) |
| Mutating the PR: remove EDIT_DATA mapping; add an unregistered catalog route; reuse a registered name; make a related-field queryset unscoped | Role test fails; enumeration fails with "no cross-tenant coverage"; router refuses the duplicate basename; the cross-tenant test fails (model-layer `TenantMismatch` surfaces) |

## Harness: do the S2-13 gates close?

### F1 (threshold leaks at the page boundary): closed for the declared class

`boundary_sizes` (scenarios.py:360), `differential_requests` (:374), `assert_list_independent_of_victim` (:420 on). T is the all-tenant row count before the extra victim row; requests are made at page sizes T and T+1, pages 1 and 2, before and after the seed, for every role in both directions and for the five outsider callers.

Mutations I applied to the harness (meta-tests run after each; real catalog routes for the leaks):

| Mutation | Meta-tests that fail |
|---|---|
| `sizes = []` (no boundary requests) | 4 (boundary leak, full scenario, world-too-big, refused-boundary) |
| Drop size T | 3 |
| Drop size T+1 | 1, but only a pinning test, no behavioural test (see H3) |
| `expect_ok` disabled | 1 |
| Victim client positive control removed | 2 |
| "Rises by exactly one" assertion removed | 1 |

Leaks injected into `ListMixin.list` of the real item route (header `X-More`): `all_count > page_size` is caught at `page_size=T`; `all_count >= page_size` is caught at `page_size=T+1`; `min(all_count, 100)` is caught (count is below the cap, so it still equals the exact count). A saturated count with a cap above the world size (for example `min(count, 1000)`) and any bucket or flag that does not move between the world sizes used is NOT detectable. The builder documents this correctly in the scenarios.py comment. Accepted.

Residual weaknesses (H1, H3 below): the check depends on the registration declaring pagination, and size T+1 has no behavioural meta-test.

### F2 (positive control): closed

The victim's own admin lists before and after; the count must equal `visible_count` and rise by exactly one. `FilteredWidget` meta-test proves a list that hides the seed fails; a wrong `visible_count` fails. Minor note: the control reads `count` only; a view whose `count` includes the row but whose `results` hides it would pass (H4, Low).

### F3 and F4 (Date and cookie normalisation removed, reason phrase and cookie attributes compared): sound

- Exact comparison is now the rule; `response_fingerprint` (scenarios.py ~322) compares status, reason phrase, every header name and value, every cookie with all attributes, and the body bytes. The meta-test lists each of Date, token value, expiry, count header and reason phrase as a difference.
- The Django test client produces no `Date` header and no cookies for these views (I printed them); a real server adds `Date` outside Django, which is not a view-level leak channel. The control pair (identical requests before the seed must be identical) fails loudly on any nondeterminism, so nothing is skipped. I ran the catalog cross-tenant file five times on SQLite and once on Postgres: no flake.
- `VOLATILE_HEADERS` (scenarios.py:39) still exists, but is used only by `_shape` (the existence-oracle comparison) and only to compare header NAMES. Not the differential. Acceptable.

### Registry fields: can they be abused to skip scenarios?

- `writable=False` and `deletable=False` require a written reason (post-init); `deletable=False` forces a 405 check; a meta-test shows a deletable route cannot claim it. Fine.
- `own_payload`: only used for the positive controls. Fine.
- `page_size_param` and `max_page_size`: see H1. Omitting them silently skips F1.
- `foreign_fk_payload` and `missing_fk_payload`: optional; omitting them silently skips the foreign-key checks. See H2.
- Production enumeration: an unregistered `catalog:` route fails with "no cross-tenant coverage"; the S1-06 name-reuse probes still pass (54 meta tests). The router also refuses a duplicate basename. No weakening found.

### Existing test changed (`test_auth_tenant_context.py`): not weakened

The pinned-permission test skips `catalog:` routes (still requires the tenant mixin and no AllowAny or IsAuthenticated) and `test_every_catalog_route_needs_a_role_permission_and_the_tenant_mixin` pins them per HTTP method with `seen == 7`. This is stricter than the old pin (per method, subclass of `CatalogViewSet`). A new `catalog:` route that does not extend `CatalogViewSet` or that adds an eighth route fails loudly. Accepted.

## Findings

### H1 (Medium, fix before the next paginated list endpoint is registered): the page-boundary check is opt-in by registration

`tests/harness/registry.py` (`page_size_param`, default None), `tests/harness/scenarios.py:360`. If a list is paginated but registered without `page_size_param`, `boundary_sizes` returns `[]` and F1 is silently skipped. Demonstrated: I registered `catalog:item-list` without `page_size_param`, injected the `all_count > page_size` header leak, and the cross-tenant test for the route passed.

Required fix: make the harness detect pagination itself. If the positive-control list response is a dict with `count`, `next`, `previous` or `results`, or has a `Link` header, and `page_size_param is None`, fail with "paginated list registered without page_size_param". Add a meta-test (paged widget registered without it must fail).

### H2 (Medium, fix before the next endpoint with a foreign key to a tenant-owned model): foreign-key checks are opt-in, and the "create in another tenant" check is vacuous for such routes

`scenarios.py:555` (`assert_foreign_fk_refused` returns silently when the payloads are None) and `:524` (`assert_cannot_create_in_other_tenant`).

- Demonstrated: with `TenantRelatedField.get_queryset` changed to `all_tenants()` (an unscoped related field, the most likely IDOR bug), the shipped harness fails (model layer raises `TenantMismatch`), but with `foreign_fk_payload` and `missing_fk_payload` removed from the registration the same broken code passes both `supplierpart` tests.
- The reason: `assert_cannot_create_in_other_tenant` always adds `tenant` and `tenant_id` to the body; this serializer refuses unknown keys before it looks at the foreign keys, so the request is a 400 for an unrelated reason and the victim-FK part of the body is never evaluated.
- It also means the "tenant in the body" injection is never tried with an otherwise valid body on FK-bearing routes.

Required fix, either of:
1. Introspect `endpoint.model`: if it has any `ForeignKey` to a `TenantOwnedModel` (other than `tenant`) then `foreign_fk_payload` and `missing_fk_payload` are mandatory unless an explicit `no_foreign_keys_reason` is given (fails in `Endpoint.__post_init__` or in the enumeration test).
2. Run the tenant-injection POST with `own_body(...)` plus `tenant` as a separate request from the victim-FK request, so each is evaluated alone.
Both are recommended. Also run `assert_foreign_fk_refused` for PUT or PATCH on detail routes (a mutable foreign key on an update is the second place the same bug lives; the catalog has none because supplier and item are immutable, I verified `PATCH supplier=<foreign id>` gives the same 400 as a missing id).

### H3 (Low): size T+1 and the `>=` threshold have no behavioural meta-test

Dropping `max(total, 1), total + 1` to `[max(total, 1)]` fails only `test_f1_the_boundary_sizes_are_the_total_and_one_more` (a pin on the numbers). `BoundaryLeakWidgetViewSet` leaks with `>`, which only size T catches. I showed a `>=` leak is caught at T+1 on the real item route, so the design is right; add a `>=` boundary view to the test app so that size T+1 is protected by behaviour as well.

### H4 (Low): positive control reads `count` only

`visible_in_list` (scenarios.py ~395) returns `count` when present. Also compare `len(results)` with `count` at size T+1 (everything fits on one page) so a view that counts a row it does not list cannot satisfy the control.

### H5 (Low, information): existence oracle does not include OPTIONS or HEAD

`assert_no_existence_oracle` (scenarios.py:208) tries GET, PUT, PATCH, DELETE. I tested OPTIONS and it is identical for foreign and missing ids, so there is no defect today; add OPTIONS and HEAD to the loop for future routes. `_shape` also compares only header names, not values (pre-existing).

### V1 (Low to Medium, fix in this PR or correct the claim): text fields accept JSON numbers and coerce them

`catalog/serializers.py:36` `StrictCharField`. `{"sku": 123}` creates SKU `"123"`; `{"sku": 1.50}` creates `"1.5"` (DRF CharField accepts int and float). This contradicts "strings must be strings" and CLAUDE.md rule 3 (no silently corrected data); for SKUs it also changes the value the user typed (`1.50` becomes `1.5`). Required fix: in `StrictCharField.to_internal_value`, refuse anything that is not `str` (code `invalid`), and test it. The same applies to `TenantRelatedField` (V2).

### V2 (Low to Medium): foreign key ids are not strict

`catalog/serializers.py:87` `TenantRelatedField`. `{"supplier": 1.5}` creates a part for supplier 1 (float truncated by the ORM); `{"supplier": "1"}` and Python-accepted Unicode digit strings resolve to the id. Required fix: accept only a JSON integer (not bool, not float, not string), like `StrictIntegerField`. Isolation is not affected (the lookup is tenant-scoped).

### V3 (Low): `unit_cost` whitespace is trimmed, negative zero is stored

`catalog/serializers.py:74` `StrictDecimalField`. `" 1"` is accepted as `1.0000` (DRF trims Decimal strings), contradicting the whitespace refusal everywhere else; `"-0"` is accepted and returned as `-0.0000`. Required fix: refuse a string that differs from its `.strip()`, and normalise or refuse negative zero. Test both.

### V4 (Low, info for the human): control characters and bidi controls are accepted in text

`sku`, `name`, `unit_of_measure` accept `"\n"`, U+202E (right-to-left override) and zero-width space (not trimmed, not refused). Not a risk in a JSON API by itself, but these are the values that S2-05 will export to CSV and that approvers will read on screen (spoofing, CSV formula injection, log lines). Recommendation: refuse C0 and C1 control characters and the Unicode bidi override and isolate characters in these three fields now; leave other punctuation alone. Not required for this PR; open a task if not done here.

### U1 (Low): non-canonical ids resolve in URLs

`/api/items/+1/` and `/api/items/<Arabic-Indic digits>/` return item 1 (Python `int()` accepts them; the route regex is `[^/.]+`). Same tenant, no isolation impact; it gives several URLs for one object (caches, logs, any path-based rate limit or WAF rule). The filters already use an ASCII-digit parser. Required fix: `lookup_value_regex = r"[0-9]+"` on the viewsets (and the same strictness for body ids, V2).

### P1 (Medium, global, separate task): deeply nested JSON gives a 500

`rest_framework.parsers.JSONParser` catches only `ValueError`; `json.loads("[" * 100000)` raises `RecursionError`, which surfaces as a 500 with a traceback in the log. Reproduced on the item create route; the same applies to every JSON endpoint (login included, which is unauthenticated). Not caused by S2-03, but this PR adds the first write endpoints that authenticated users can hit with large bodies. Required fix (separate task, assign to backend-dev): a project JSON parser subclass that catches `RecursionError`, returns the standard 400 `parse_error`, and a body size cap sized to the API (the default 2.5 MB limit currently returns an empty-body 400, see I2).

### R1 (Low): `require()` builds a new class on every request

`catalog/views.py:74-76` calls `require(action)()`, and `accounts/permissions.py:66` creates a class with `type(...)` each time. Not a security defect; it is garbage per request and defeats any identity-based check of the permission class. Fix: build `CAN_VIEW = require(Action.VIEW)` and `CAN_EDIT = require(Action.EDIT_DATA)` once at module level and return instances.

### Judgement items (no defect found)

- Method to permission mapping (`views.py:74`): `SAFE_METHODS` gets VIEW, everything else (including unknown verbs) EDIT_DATA. The permission check runs before method dispatch, so approvers and viewers get 403 even for a method the route would answer 405 (admin gets 405 for DELETE on items); both are consistent for foreign and missing ids, so there is no existence oracle. HEAD and OPTIONS need only VIEW; OPTIONS metadata for PUT and POST is shown only when the caller has EDIT_DATA (DRF clones the request with the method and re-runs `get_permissions`; verified).
- IDOR in URLs, bodies, filters, search, ordering: none (tables above). `tenant` and `tenant_id` in body, query and `X-Tenant` header are refused or ignored.
- Mass assignment: unknown keys refused (`unknown_field`); `id` and the three read-only embedded names are accepted and ignored, as documented.
- `_save` re-validation (`views.py:102`): the inner `atomic()` is a savepoint, so the outer transaction survives the `IntegrityError`; the re-validation can only convert a duplicate into the 400 it should have been; if the fresh validation passes the original `IntegrityError` is re-raised (500, loud). It cannot loop and cannot mask a CheckConstraint, NOT NULL or foreign key violation. A real two-thread race test is not in the suite (the test simulates it by blinding `validate_sku`); the logic holds on read-committed Postgres. Accepted.
- `select_for_update(of=("self",))` with `select_related` on supplier parts: works on Postgres (full suite green, my own run of delete and patch on parts). The lock is taken before the snapshot used for the audit diff, so the diff is correct under concurrency.
- in_use 409: `ProtectedError` is raised by the collector before any SQL; leaving the atomic block by raising rolls the audit event back (verified: event delta 0 on SQLite and Postgres).
- No-op write (decision 4): rule 5 says every mutation records an event; a no-op writes the same values back. Accepted (recommendation below).
- A PUT with omitted optional fields (`pack_size`, `is_active`) leaves them unchanged rather than resetting to defaults (PUT behaves like PATCH for those). Not a security issue; note for the API contract.
- Pagination cost: max page size 100, 9-digit page numbers bounded, `count` query per list; fine for the MVP. Search over three joined columns with `icontains` is unindexed; fine at MVP scale, watch it when tenants have 100k rows.
- No throttling on the catalog routes (authenticated users only). Note for later (S1-14 or a rate-limit task); login is throttled.
- Row ids are global sequences (S2-13 F6 note): ids visible to a tenant reveal the platform-wide creation rate. Info; no change requested.

### Information only

- I1: `?format=api` and `?format=xml` return 404 `{"code":"error"}` while `?format=json` returns 400 unknown_parameter. DRF's format override runs before the view. Harmless inconsistency.
- I2: a body over Django's default limit returns an empty 400 (not JSON). Cosmetic.
- I3: DRF's `JSON parse error - ...` detail is English in the Spanish response (rule 7). It comes from DRF, not this PR; fix with the parser subclass of P1 (translate the detail).
- I4: view docstrings are served by OPTIONS (`description`) in English only; the PR docstrings include internals ("Deletable unless a purchase refers to the part (409 `in_use`)"). Set `metadata_class` to a minimal one or set `description` explicitly when the OpenAPI work lands.
- I5: duplicate JSON keys, last wins (`{"sku":"D1","sku":"D2"}` creates D2). Python behaviour; harmless.
- I6: `search=%00` returns 400 with `errors` as a list and code `invalid_request` rather than `invalid_search`. Cosmetic.
- I7: `ordering=+sku` and a leading space are accepted (trimmed). Cosmetic, but contradicts "never silently corrected"; fine to refuse.
- I8: `search=ı` matches `i` on Postgres only (case folding). Cosmetic.

## Audit (rule 5): satisfied

Every create, update and delete calls `record_created`, `record_updated` or `record_deleted` in the same `transaction.atomic()` as the write (views.py:142-187). Event types `item.created`, `item.updated`, `supplier.*`, `supplierpart.created|updated|deleted`. Update payloads are diffs of changed fields only, snapshot excludes `tenant`. No secrets in the models. Failed audit writes roll the mutation back (the PR tests this; the helper itself refuses outside a transaction). Refusals (400, 403, 404, 405, 409) record nothing. The 16 KB cap cannot be reached with these field limits even in the worst case (all astral characters), which I checked.

## i18n (rule 7): satisfied, with I3

19 new strings in `.po` and `.mo` for both languages; the scan test now includes `catalog/*.py`. All catalog-originated messages were Spanish in my 26-case probe. The only English residue is DRF's JSON parse error (I3). Nothing user-facing is hardcoded in the new code.

## Production code changed for the S1-12 ban scan: no protection reduced

The diff touches no file in `accounts/`, `tenants/`, `audit/` or `history/`; the only existing production file changed is `config/urls.py` (one include). `ApiError` is a plain `APIException` with an `extra` dict, rendered by the existing `accounts.errors.api_exception_handler` (which merges `extra` into the body); it echoes only a query parameter NAME (never a value or an id) and is JSON-encoded. The scoped manager is used everywhere (`Item.objects`, `Supplier.objects`, `SupplierPart.objects.select_related`, `Location.objects`, related fields `_related_model.objects`); no `all_tenants()`, `QuerySet` name, `type(x)` or `_default_manager` in production code.

## Dependencies and licences

None added (pyproject unchanged). OpenAPI decision below.

## Deviations from the unapproved design package (note only)

Error body `{code, detail, errors|param}` (no `request_id`), `search` instead of `q`, 403 codes `permission_denied` and `no_active_tenant`: consistent with the existing S2-01 handler. Frontend work must wait for the design approval and for these to be decided; nothing here is a security issue.

## Required fixes (summary)

| Id | Severity | Fix | When |
|---|---|---|---|
| H1 | Medium | Harness detects pagination and requires `page_size_param` | Before the next paginated list; recommended in this PR |
| H2 | Medium | FK checks mandatory for FK-bearing models; tenant-injection tried with a valid body | Before the next FK endpoint; recommended in this PR |
| V1 | Low-Medium | `StrictCharField` refuses non-strings | This PR, or correct the "nothing is coerced" claim |
| V2 | Low-Medium | `TenantRelatedField` accepts JSON integers only | This PR, or correct the claim |
| V3 | Low | Refuse whitespace in `unit_cost`, handle `-0` | This PR |
| U1 | Low | ASCII-digit `lookup_value_regex` | This PR |
| R1 | Low | Module-level permission classes | This PR (trivial) |
| H3, H4, H5 | Low | Meta-test for `>=` and results-vs-count; add OPTIONS and HEAD to the oracle | With H1 and H2 |
| P1 | Medium (global) | JSON parser catches `RecursionError`, translated parse error, body cap | New task, backend-dev |
| V4 | Low | Refuse control and bidi characters in text fields | New task before S2-05 |

## Decisions for the human (my recommendations, not choices)

1. OpenAPI schema (the backlog Done-when names it; S2-07 generates the typed client from it). Recommendation: `drf-spectacular` (BSD-3-Clause; its dependencies PyYAML, uritemplate, jsonschema, inflection, attrs are MIT or BSD; the licence check must be recorded in its own PR). DRF's built-in generator is deprecated upstream and slated for removal; a hand-written spec drifts from the code and cannot be verified. Open a separate task (S2-03b) that: adds the dependency, documents the custom error body (`{code, detail, errors|param}`) and the strict field types, commits the generated schema, and adds a CI test that regenerates it and fails on a diff. The schema route must be registered in the harness or allowlisted with a reason (it exposes route and field names; serve it to authenticated users only unless the human decides otherwise). Until it exists, S2-03 cannot be marked Done against its Done-when; that is for the scrum-master and the human, not a security block.
2. Supplier part on a deactivated item or supplier: allowed today. Recommendation: refuse with a field error code (for example `inactive`) on create, and allow updating existing parts. A new commercial relationship with a deactivated record is the case approvers will not expect; the SOW does not decide it, so this is yours.
3. Unknown query parameters are a 400. Recommendation: keep strict for the catalog (rule 3, and the harness depends on it to find unregistered parameters), and tell frontend-dev to send nothing but the documented parameters. Do not ignore unknown ones.
4. No-op PATCH writes no audit event. Recommendation: accept. Nothing was mutated; an empty event would add noise to the trail an approver reads. If the human wants "who touched the record", record it as an access log, not an audit event.
5. `supplier` and `item` of a part are immutable. Recommendation: accept; purchases refer to the pair, and mutable foreign keys would need the update-path foreign-key harness check (H2) first.
6. Case-sensitive SKU and names, no trimming. Recommendation: accept for the MVP, and refuse (as now) leading or trailing spaces. Case-insensitive uniqueness needs a migration and differs between SQLite and Postgres; revisit when importing real files in S2-05 (two SKUs differing only by case will be a data-quality warning there).
7. Money must be a string or integer, floats refused. Recommendation: accept, and document it in the OpenAPI schema. Fix V3 so the rule is consistent.

## Items for later tasks

- S2-04 (history endpoints): reuse `CatalogViewSet`; its list endpoints inherit the boundary check only if H1 is fixed first. Every FK-bearing endpoint needs H2.
- S2-05 (import): V4 (control and bidi characters), case-insensitive SKU collisions, row-level errors must not echo another tenant's data.
- P1 as a global task.
- Rate limiting for authenticated API calls.
- When purchase proposals arrive (approval workflow): per-method permission pinning like `test_every_catalog_route_needs_a_role_permission_and_the_tenant_mixin` should be copied for the approve endpoint.

## Re-review

After the owning agent addresses V1 to V3, U1 and R1 (and H1, H2 if done here), I will re-run the mutation set above and update this verdict. If the human accepts the harness gaps as a follow-up, the verdict for S2-03 itself stands as APPROVED WITH CONDITIONS: the harness tasks H1 and H2 must exist and be scheduled before S2-04 registers its first list endpoint.

---

# Re-review (commit c204889, diff 263358e..c204889)

Reviewer: security agent. Scratch worktrees and a throwaway `postgres:16-alpine` container (`secrev-s203-pg2`, port 55470) were used and removed; no repo file other than this report was touched.

## Verdict: APPROVED (not blocked)

All conditions of the first review are met: V1, V2, V3, V4, U1, R1, H1, H2, H5. No regression in permissions, audit or enumeration. No new finding above Low. P1, OpenAPI, H3 and H4 stay deferred by decision (below). Evidence: full backend suite on real Postgres 16, 1326 passed and 4 skipped (includes my 2 scratch probe tests); SQLite harness, meta and catalog files, 247 passed.

## Re-run attacks

| Attack | Result |
|---|---|
| Type confusion on every writable field of items, suppliers, parts (int, zero, negative, float, 3.0, true, false, null, arrays, objects, 10**40, numeric string, fullwidth digit, exponent string, control, bidi, newline, C1, empty, leading space) | Only legitimate values are accepted. Text fields take only JSON strings (a numeric JSON value is `invalid_type`); integers only JSON ints; booleans only true or false. Accepted 201s: 38, audit events created: 38 (one per mutation, none for the many refusals). |
| Related ids (`supplier`, `item`) as float, 1e3, true, `"1"`, fullwidth, `"abc"`, foreign id, missing id | All the same 400 `does_not_exist`, id not echoed; only an exact own-tenant integer is accepted. |
| `unit_cost`: `"-0"`, `"-0.0000"`, `"-.0"`, `"+1"`, `"1E2"`, `"1e2"`, NaN, `-Infinity`, `"."`, `"1."`, `".5"`, fullwidth and Arabic digits, trailing space or newline, 41 digits, comma, hex, underscore | All refused (`invalid`, `negative_zero` or digit limits). `"12.5000"` and integer 12 accepted. Note: `".5"` and `"1."` are refused as well; acceptable, document it. |
| URL ids on detail routes, all methods incl. HEAD and OPTIONS: `+id`, `0id`, space, trailing space or tab or newline, fullwidth, Arabic-Indic, `id_`, 30 digits, 0 | All 404 `not_found` JSON (HEAD empty 404); the canonical id works. DELETE on items stays 405. OPTIONS stays 200 for any id (unchanged, no oracle). Parts: `+id` and fullwidth GET and DELETE are 404. |
| Control and bidi characters in `search`, `ordering`, filters, `page`, `page_size` | Never a 500. Search treats them as plain text (no match); ordering and filters with them are 400 except a trailing newline on ordering, which is trimmed (I7, cosmetic, unchanged). Fullwidth digits in `supplier`, `item`, `page`, `page_size` are 400. |
| Permissions per method (shared permission instances) | `HasAction` holds no per-request state (only the class attribute `action` and a role lookup from the request), so sharing instances is safe. Per-method pin test still passes, and my earlier role by method matrix behaviour is covered by `test_roles_*` (unchanged). Mutating EDIT_DATA to VIEW still fails the role tests (first review). |
| Audit | One event per accepted mutation, none per refusal (38 and 38 above); in_use delete still rolls the event back (suite green on Postgres). |
| Enumeration | An unregistered `catalog:` route still fails; duplicate basename still refused; name-reuse meta-tests pass. |

## Harness mutations (each applied alone to a clean copy)

| Mutation | Outcome |
|---|---|
| Register `catalog:item-list` without `page_size_param`, add the `all_count > page_size` leak | FAILS: "paginated list registered without page_size_param ... Declare them" (H1 works) |
| Same, with the pagination detection disabled | Passes (as expected); the meta-test `DID NOT RAISE` fails, so the detection is itself protected |
| Omit `foreign_fk_payload` and `missing_fk_payload` on `catalog:supplierpart-list` | FAILS at registration (`ValueError`, names the FK fields; a written `no_foreign_keys_reason` is the only way out) (H2) |
| Related queryset switched to `all_tenants()` | FAILS (POST naming a foreign id) |
| Related queryset unscoped on update only | FAILS: "PUT naming another tenant's related id answers differently from an id that exists nowhere (400 vs 400)" |
| Same, with the new update foreign-key check disabled | Passes: so that check is what protects the update path, and a meta-test covers it |
| Remove the "valid body plus `tenant` key must be refused because of the tenant key" check | Meta-test fails (`DID NOT RAISE`) |
| Serializer made lenient (ignores the `tenant` key) | Passes correctly: the row lands in the caller's tenant (201 accepted only then) |

## Residual issues (all Low, none blocking)

- **R-H1 (Low): pagination detection does not cover a bare top-level JSON array or a pagination signalled by a custom header.** `looks_paginated` (scenarios.py) recognises the `count`, `next`, `previous`, `results` keys and a `Link` header, which is every DRF paginator (page number, limit offset, cursor) and the project's `CatalogPagination`. A hand-written view that returns a plain array truncated at N with a custom "has more" header would still skip F1. S2-04's lists are built on `CatalogViewSet` and so are detected. Do NOT block S2-04 on this. Cheap follow-up (with H3 and H4): make a list registration declare either `page_size_param` or an `unpaginated_reason`, so that the choice is explicit and reviewed.
- **R-V4 (Low): invisible characters are only partly refused.** Control characters (category Cc) and the listed bidi marks are refused. Zero-width space and joiner (U+200B, U+200D), U+2060, U+FEFF and format characters in general are still accepted in `sku`, `name`, `unit_of_measure` (I confirmed U+200D). They can make two SKUs look identical. Consider refusing category Cf (format) except where needed, in S2-05 where imports meet the same values. Not a security flaw of this PR.
- **R-I7 (Info):** a trailing newline or leading `+` in `ordering` is trimmed, and `.5`/`1.` are refused for money; documentation items.

## Still deferred, by decision

P1 (nested JSON 500, S2-19), OpenAPI (S2-03b), H3, H4. OpenAPI remains an unmet Done-when item for the scrum-master.

## Decisions for the human (unchanged, with recommendations)

1. OpenAPI schema: `drf-spectacular` (BSD-3-Clause) in a separate task (S2-03b) with a CI test that fails when the schema drifts and the custom error body documented; schema route authenticated or allowlisted in the harness with a reason.
2. Parts on deactivated items or suppliers: stays as built (your decision). My recommendation remains to refuse new parts with a field error and allow edits to existing ones; revisit when purchase proposals use supplier parts.
3. Unknown query parameters are 400: keep strict.
4. No-op PATCH records no audit event: accept.
5. `supplier` and `item` immutable on a part: accept (the update foreign-key harness check now protects this path if it ever changes).
6. Case-sensitive SKU and name, no trimming: accept for the MVP; revisit at S2-05.
7. Money as string or integer, floats refused: accept, and document it in the schema.
8. S2-04: no block. Schedule R-H1's explicit `unpaginated_reason` and H3, H4 as a small harness task before the first list that does not use `CatalogPagination`.
