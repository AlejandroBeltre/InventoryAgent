# S2-32 security review: prove `page_size_param`, pin the unpaginated lists

PR #46, branch `claude/project-thread-d7hblk` (head ac1cf10, diff `origin/main...HEAD`). Reviewer: security agent.
Scope: `backend/tests/` only (4 files): `harness/registry.py`, `harness/scenarios.py`, `test_cross_tenant_endpoints.py`, `test_harness_meta_s203.py`. No production code, no migration, no new dependency. Under review: findings 1 and 2 of `S2-24-review.md`. Finding 3 (page parameter fixed as `page`) is deliberately left for the first limit-offset or cursor list.

## Verdict: APPROVED (not blocked)

Findings 1 and 2 are closed as specified, and the condition in `S2-24-review.md` is met once this is merged. No existing check became weaker. The new tests fail for the right reason. One narrow way to misread the parameter and still pass remains (finding 1 below, Low). It needs an unusual view, no production list has it, and a one-line change closes it.

## Evidence

Everything here is my own run, in a scratch copy outside the repo with its own virtualenv and a throwaway Postgres 16 on 127.0.0.1, removed afterwards. Nothing below is author-reported unless it says so.

| Check | Result |
|---|---|
| Full backend suite, Postgres 16, 8 parallel processes with one database each | 2263 passed, 4 skipped (matches the author). One of these, `test_grants_script_lists_exactly_the_protected_tables`, first failed because my copy held only `backend/`; `test_platform_audit.py` passed from a full copy |
| Two meta-test files and `test_cross_tenant_endpoints.py`, SQLite | 94 passed |
| ruff check and ruff format (backend) | Clean |
| mypy | Clean, **author-reported**. My run crashed inside mypy 2.5.0 (an internal error, not a type error), so it says nothing either way; CI must be green |

### Mutations (each alone, the same three files, SQLite)

| Mutation | Tests that fail |
|---|---|
| Remove the row-count comparison | 1 |
| Weaken it to "no more than owned" | 1 |
| Ask for `owned` rows instead of `owned - 1` | 1 |
| Remove the call to `assert_page_size_param_is_read` | 1 |
| Remove the two-row minimum | 1 |
| Remove the blank-name rule | 1 |
| Remove the `count` comparison in the refactored `visible_in_list` | 2 (the S2-24 H4 tests) |
| Switch `catalog:item-list` to `unpaginated_reason` | 2: the pin, and the endpoint's own scenario |

The author reported exactly one failure for each of five mutations. I agree on four. The last gives two, because the harness also sees that the list looks paginated. That is stronger than claimed, not a problem.

### Probes: can a view misread the parameter and pass?

Leaking views (`>` and `>=` at the boundary) run through `run_all_scenarios`, SQLite.

| View behaviour | Result |
|---|---|
| Ignores the parameter; default size 1 to 13, 15, 20, 25, 30, 40 or 60 | All fail |
| Clamps silently at 2 to 12, 14, 15, 17, 18, 20 to 22, 24, 25, 28, or eight sizes from 30 to 99 (registration says 100) | All fail |
| Same for a read-only list, which seeds fewer rows (clamps 3 to 11, 14, 17, 21, 24) | All fail |
| Falls back to a default above a limit (7 combinations) | All fail |
| Rounds the size up or down to a fixed set | All fail |
| Reads the parameter only for admins | Fails |
| Reads the parameter only when `page` is absent | **Passes: the leak is missed** (finding 1) |
| Each of the 9 production lists, correct registration | Pass; the proof runs 4 times (once per role) in each direction, first with 4 or 5 owned rows |
| Each of the 9 production lists, `page_size_param="per_page"` | All 9 fail (400 on the boundary request) |

## Are the findings closed?

- **S2-24 finding 1: closed.** All three required steps are done: the proof (`scenarios.py:431-452`, called at :554), the blank-name rule (`registry.py:140-141`) and the meta-test. The call sits after the check that the victim sees every owned row, and it runs for every member role in both directions.
- **S2-24 finding 2: closed.** `test_the_unpaginated_production_lists_are_pinned` (`test_cross_tenant_endpoints.py:36-44`) compares the production registry with an empty set by equality, so both an addition and a stale entry fail. A blank reason cannot hide, because registration refuses it. The message asks for the security check of the queryset. The pin makes a false reason visible; it does not detect one, which is what was required.

### The two cases raised in the request

- **The default page size equals the size asked for.** This cannot pass. The harness first requests T+1 rows with the same parameter and requires all `owned` rows back. A view that ignores the parameter gives the same page both times, so it cannot return `owned` rows and then `owned - 1`.
- **Clamping.** The helper alone does not see a clamp at or above `owned`. The full scenario covers it in two overlapping ways. A clamp above the first total T still allows the first boundary to be crossed, so the leak is caught. A lower clamp hides rows once the victim owns more than the clamp, so the positive control fails. In the test app T starts at 6 and the victim ends with 21 rows. This overlap depends on the seeding; see finding 2.

## Did an existing check become weaker?

No. `visible_in_list` accepts and refuses the same bodies as before: 200 is still required, a bare array is still counted by length, a dict still needs a `results` list, and `count` must still equal the rows. `_list_body` only moved the first three rules, and the mutation above shows the `count` rule is still protected. The proof uses `_list_body` rather than `visible_in_list`, which is correct: on a page that is short on purpose, `count` is larger than the rows listed. The registry change only adds a rule.

## Can the new tests pass for the wrong reason?

No.

- The misread-parameter test first shows that the leaking view passes with the proof switched off, then matches the specific message, with the parameter name and the row count, through both the helper and the full member scenario.
- The one-row test passes `owned=1` directly to the helper, so it checks the guard and not a real one-row world. That is enough: removing the guard fails it, and the full scenarios always seed at least two victim rows.
- The blank-name test matches its own message, not the "exactly one" rule.

## Findings

### 1 (Low, follow-up): the proof request is not shaped like the boundary requests

`backend/tests/harness/scenarios.py:446`, compared with `:400`.

The boundary requests send the page size together with `page=1` or `page=2`. The proof sends the page size alone. A view that uses the parameter only when `page` is absent passes the proof, answers every boundary request with its default page, and its boundary leak is missed. I reproduced this. It is Low because the behaviour is unusual and no current route has it: `CatalogPagination.get_page_size` does not look at `page`.

Required fix (`backend-dev`, here or in the next harness change): add `"page": "1"` to the query at :446. In the scratch copy this refused the probe, and all 94 tests in the three files still passed.

### 2 (Info): `max_page_size` is declared but not proved

`backend/tests/harness/scenarios.py:368-379`.

A view that silently clamps below the declared maximum is caught today only through the overlap described above. If the test world later starts with many more rows of a model than one tenant ends up owning, a clamp between those two numbers could pass unnoticed. No production list clamps: `CatalogPagination` answers 400 above 100.

Required fix: none now. Recheck this if the world's seeding changes in that way.

## Actions

| Finding | Severity | Owner | When |
|---|---|---|---|
| 1 | Low | backend-dev | This PR or the next harness change; before the first list endpoint not built on `ListMixin` |
| 2 | Info | backend-dev | Only if the world's seeding grows |
| S2-24 finding 3 (carried over) | Info | backend-dev | With the first limit-offset or cursor list |

PR #46 is **not blocked**. As a Security-critical task it still needs the human's review.

## Re-review (commit 5d235af)

Scope: `git diff ac1cf10..5d235af` only (`harness/scenarios.py`, `test_harness_meta_s203.py`). The sections above describe ac1cf10; line numbers have moved by one or more.

**Updated verdict: APPROVED (not blocked). Finding 1 is closed.** There are no new findings. Finding 2 (Info) and S2-24 finding 3 (Info) stay open as listed; neither needs work now.

- **Fix:** the proof request (`scenarios.py:447`) now sends `page=1` with the page size, the same query shape as the boundary requests. Its comparison and the two-row minimum are unchanged, so no check became weaker.
- **New test:** `test_s2_32_a_page_size_ignored_when_a_page_is_named_is_flagged` runs the leaking view that ignores the size when a page is named, and matches the proof's own message, so an ordinary leak failure cannot satisfy it.

My own run, in a new scratch copy on SQLite, removed afterwards:

| Check | Result |
|---|---|
| Two meta-test files and `test_cross_tenant_endpoints.py` | 95 passed (matches the author's 69 and 26) |
| Remove `page=1` from the proof line alone | Exactly 1 failure, the new test |
| ruff check and ruff format (backend) | Clean |
| mypy | Clean, **author-reported** |
| Full suite on 5d235af | Not rerun; CI must be green |
