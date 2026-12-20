# S2-13 security review: harness differential leak check for list endpoints

PR #14, branch `task/S2-13-harness-differential` (commit 3987d31). Reviewer: security agent.
Scope: `backend/tests/harness/scenarios.py` and `backend/tests/test_harness_meta.py`. Tests only; no production code.
Origin: gate G1 of `docs/security/S1-06-review.md` (numeric or non-marker leaks such as an `X-Total` header).

## Verdict: APPROVED (not blocked)

The Done-when is met and the check does what it claims for the leak class G1 named. I found no defect that makes the check fail open for an exact all-tenant count or an unknown header or body field. The findings below are limits of the check. None needs fixing before merge. F1 and F2 should be done before the first paginated or filtered production list endpoint is registered (S2-03 and later). I verified the points below by running code and mutating a scratch copy (deleted afterwards); no repo file was touched.

Done-when check:

| Item | Result |
|---|---|
| Extra victim row seeded; attacker's status, body and headers identical before and after | Yes. `assert_list_independent_of_victim` (scenarios.py:368-398). It runs for every role in both directions (scenarios.py:537) and for the 5 outsider callers (scenarios.py:563-574). |
| Meta-test: all-tenant count in a header fails | Yes (`test_s2_13_all_tenant_count_in_a_header_is_flagged`, plus a full-scenario variant). |
| Meta-test: count in the body fails | Yes. |
| Meta-test: correct scoped view passes | Yes. |
| Production enumeration still fails on uncovered routes | Unchanged. The `find_coverage_problems` tests still pass. |
| Existing scenarios kept | Yes. The diff only adds; the one added call sits between existing checks. |

Test results on the branch (SQLite, `DJANGO_DEBUG=1`): full backend suite 537 passed, 7 skipped, twice. The meta and cross-tenant files take about 3.4 s, so cost is fine. See F8 for one unexplained intermittent failure.

## What I tried to break, and the outcome

Leaks injected into the test-app `WidgetViewSet.list` and run through `_differential`:

| Leak | Caught? |
|---|---|
| `X-Total` = all-tenant count (header) | Caught |
| All-tenant count in a body `meta` key | Caught |
| `X-Total` on HEAD only | Caught (HEAD is really run) |
| `X-Total` only when `?ordering=` is present (one of the `list_attacks` variants) | Caught |
| `X-Total = min(count, 3)` | Caught (count is below the cap) |
| `X-More = count > 50` (threshold, cap, `has_more`) | NOT caught (F1) |
| Count encoded in a 32-character `csrftoken` cookie value | NOT caught (F3, masked by N2) |
| Count in the `expires` attribute of a cookie | NOT caught (F3, dropped by N2) |
| Count in a view-set `Date` header | NOT caught (F3, dropped by N1) |
| Count in `response.reason_phrase` | NOT caught (F4) |
| Leak only when an unregistered query parameter such as `?stats=1` is present | NOT caught (F6, by design: `extra_query_params` is opt-in) |

Mutations of the harness itself, run against the 9 `s2_13` meta-tests (each applied alone to a clean copy):

| Mutation | Meta-tests that fail |
|---|---|
| Never seed the extra row | 5 of 9 fail |
| Compare `before` with itself instead of `after` | 5 of 9 fail |
| Fingerprint ignores all headers | Header and Content-Length tests fail |
| Fingerprint ignores cookies | Cookie test and normalisation test fail |
| Drop `X-*` headers from the fingerprint | The `X-Total` tests fail |
| Skip the outsider loop | Only the spy test fails (acceptable, see F5) |
| Variants limited to GET | Cookie test fails (by an incidental effect, see F5) |
| Drop HEAD only | All 9 pass (F5, the HEAD test is vacuous) |
| Drop the `list_attacks` query variants | All 9 pass (F5) |

## Findings

### F1 (Medium, not blocking; fix before the first paginated list endpoint, S2-03): a single extra row cannot show threshold or boundary leaks

`scenarios.py:368-398`. The differential changes the victim by exactly one row, and the victim already holds at least 3 rows by then (`run_member_scenarios` seeds 2, and `assert_list_excludes_other_tenant` seeds another). Any leak that is a function of the all-tenant count and does not change between n and n+1 passes. Examples:

- `has_more` or `next` computed from an unscoped total against page size 50, where the total never crosses 50 inside the test.
- A saturated count such as `min(count, 100)`.
- A bucket such as "1-10".
- A boolean "other tenants have data".

I demonstrated `X-More = count > 50` passing. The exact-count leaks that the common DRF paginator produces (`count`, `X-Total`, a `Link` header with a page number) are caught, so this is not a hole for the likely mistake. It is a hole for cursor or "has_more" pagination, which S2-03 may well use.

Required fix: for endpoints that paginate, make the harness cross the boundary. Either override the page size to a small value (for example 2) inside the harness settings, or add an optional `Endpoint.differential_extra_rows` or `page_size_override` that seeds past one page before the "after" round. Document that a leak keyed to a threshold above the seeded rows is not detectable. Assign to S2-03 (its list-endpoint registration) or a small S2-13 follow-up. The builder's note that only one row is seeded is accurate, but the check should not be described as covering "any leak of the count".

### F2 (Medium, not blocking; fix before the first filtered list endpoint): no positive control that the seeded row is visible in the list

`scenarios.py:391`. `seed(endpoint, victim)` is assumed to add a row the endpoint can list. If the list filters rows out (for example a PO list that shows only `APPROVED`, or a list with a default status filter) the seeded row is not in the victim's own view. A leak computed over that same filtered set, such as a count of approved POs across all tenants, would then not change between rounds and the check would pass vacuously. The registry already has `visible_count` for the own-count check, so the machinery exists.

Required fix: add a positive control to `assert_list_independent_of_victim`, or to the registry contract. After seeding, the victim-side view must change: for example `own_count(endpoint, victim)` increases, or a victim-tenant client's list response differs before and after. Fail loudly if it does not ("the seeded row is not visible in this list; set `seed` or `visible_count`"). Assign to S2-03, or to a follow-up on S2-13 if it is small.

### F3 (Low, not blocking; recommend narrowing now): normalisations N1 and N2 are inert in the test client but create blind spots

- I printed the headers and cookies of GET, HEAD and OPTIONS list responses under the test client. There is no `Date` header and no cookies at all. N1 and N2 therefore hide nothing today, but they also buy nothing today.
- Both are blind spots in principle. A view-set `Date` header carrying a count passes (demonstrated). A `csrftoken` cookie whose 32-character value encodes a count passes (demonstrated). A cookie whose `expires` attribute carries a count passes (demonstrated).
- The threat model is an accidental leak, not a malicious view. The accidental versions (a count in a cookie named `csrftoken` with a 32-character value, or in `Date`) are very unlikely, so I rate this Low.
- Judgement per normalisation:
  - N1: sound as a clock, but dead code and blind to a view-set `Date`. Prefer to remove it, or drop `Date` only when the value parses as an HTTP date.
  - N2 value masking: acceptable only because the shape check (32 or 64 `[A-Za-z0-9]`, or 32 `[a-z0-9]`) rejects short numeric values. A random-looking token carrying a count would pass.
  - N2 `expires` drop: harmless, because `max-age` and the other attributes stay compared.
- Not normalised, correctly: Content-Length, ETag, Last-Modified, Link, Vary, Allow, `X-*`, status, body bytes. That is the right default.

Required fix (recommended, low effort): remove N1 and N2 until a real production endpoint produces a `Date` or a rotating cookie, then add the narrowest possible rule under a security review. If they stay, add one sentence to the block comment saying they are currently inert.

### F4 (Low, not blocking): `reason_phrase` and falsy cookie attributes are not in the fingerprint

`response_fingerprint` (scenarios.py:322-334) compares status code, headers, cookies and content. `response.reason_phrase` is on the wire in the HTTP status line and is not compared; a count in it passes (demonstrated). Cookie attributes with falsy values are filtered (`if v`), which is harmless today. Required fix: include `reason_phrase` in the fingerprint tuple (one line). Also mention `charset` and `streaming` if cheap.

### F5 (Low, not blocking): meta-test strength

The meta-tests catch the intended leaks, but several do not prove what they claim:

- `test_s2_13_a_leak_only_visible_in_head_content_length_is_flagged` is vacuous for HEAD. The padded body already changes the GET response, so removing HEAD from the variants still passes all 9 tests (mutation M3b). A real HEAD-only leak was caught in my separate experiment, so HEAD does run; the test just does not show it. Required fix: add a view that leaks on HEAD only, or rename the test.
- Dropping the `list_attacks` query variants (M8) passes every meta-test. No test shows that a leak behind a query parameter is caught. In my experiment a leak behind `?ordering=` was caught by the real code. Required fix: add that test.
- `test_s2_13_the_differential_runs_in_the_full_scenario_for_every_role` asserts `len(members) == 2 * len(Role)` using a `"@" in label` heuristic. It does not check direction (A vs B and B vs A) and only checks 3 of the 5 outsider labels (`inactive-membership` and `deactivated-tenant` are not asserted). Required fix: assert the exact label set.
- The outsider callers have no behavioural meta-test; only the spy test would fail if the loop were removed (M7). That is acceptable because their responses are plain denials, but a spy is not proof the comparison is meaningful.
- The cookie meta-test passes by an incidental effect. The Django test client stores the cookie and Django's CSRF middleware rotates an invalid `csrftoken` on the next request. With a GET-only variant list the test fails with "nondeterministic" rather than "differential leak" (M3). Required fix: use a cookie name unrelated to the framework cookies, which is also a better demonstration of the leak class.

### F6 (Info; human decision where noted): scope limits and the volatile-field hook

- Unregistered query parameters: only `list_attacks` plus `Endpoint.extra_query_params` are tried. The enumeration cannot know a view's custom parameters. Reviewers of each new list endpoint must make sure `extra_query_params` lists them (fits the S2-03 checklist).
- List endpoints reached by POST (search) or by a custom `@action`: not covered by the differential (only `kind == "list"` GET, HEAD and the listed variants). Nothing registered today needs it. Treat any such endpoint as needing its own differential variant when it appears.
- Timing and response-size side channels beyond Content-Length are out of scope and not claimed.
- Ids returned on create (auto-increment ids reveal tenant count) are not a list-endpoint leak and are not covered. Note for S2-03 PO and import creation: use UUID or per-tenant sequences if ids are shown.
- Nondeterminism: the control round (identical requests before seeding) fails loudly with "nondeterministic", with no skip. This is the right default. A control that passes two identical requests followed by a changed third is exactly what the check needs. The state carried by the client cookie jar can add noise, but it fails loudly, never silently.
- Volatile-field hook (`volatile_json_keys`, human decision): if a future endpoint has legitimate volatile fields such as `generated_at` or a request id, I recommend a per-endpoint, body-only hook that names exact JSON paths (never headers, never wildcards), with a written reason in the registry and a security review of each entry. Do not add a global mask. I do not recommend building it until a real endpoint needs it. Nothing in this PR requires the decision.
- Option B and token scenarios (S2-01) are untouched, as stated.

### F7 (Info): side effects of seeding an extra victim row

`seed(endpoint, victim)` adds 1 row per call; the member scenario calls it for 8 role/direction pairs and the outsider loop calls it 5 times on tenant B. Rows are never cleaned up, but the rows live inside the test transaction and roll back. Later checks use `own_count` and snapshots taken at the time of the check, so I found no pollution of other scenarios (the full backend suite passes). The cost is acceptable: about 14 variants x 3 rounds per role and direction, with the whole harness meta and cross-tenant files taking about 3.4 s. A seed function that is not idempotent or violates a unique constraint on the second call would fail loudly, not silently.

### F8 (Info, unverified): one intermittent failure in the source-scan test

During review, `tests/test_tenant_hardening.py::test_no_unscoped_call_sites_outside_allowlist` failed on 2 of 6 full-suite runs in my scratch copy (message about `accounts/_write_guard.py:44 .cursor(`), and passed on the main checkout and on the other runs. My scratch worktree was being modified by another agent's cleanup while I ran, and the branch does not touch that test or file, so I attribute it to my environment and do not count it against S2-13. If it also appears in CI, it should be opened as a separate task for the S1-05 owner.

## Summary of required fixes

| Id | Severity | Fix | Owner and timing |
|---|---|---|---|
| F1 | Medium | Cross the page boundary (small page size or more seeded rows) for paginated endpoints | S2-03 or an S2-13 follow-up, before the first paginated list is registered |
| F2 | Medium | Positive control that the seeded row is visible in the list | S2-03 or an S2-13 follow-up, before the first filtered list is registered |
| F3 | Low | Remove or narrow N1 and N2 | backend-dev, optional in this PR |
| F4 | Low | Add `reason_phrase` to the fingerprint | backend-dev, optional in this PR |
| F5 | Low | Strengthen the meta-tests listed | backend-dev, optional in this PR |

None blocks the merge of PR #14. Because the diff is tests-only and the check is stricter than before, merge is safe; the human can decide whether to ask for F3 to F5 in this PR or fold them into S2-03.
