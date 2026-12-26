# S2-24 security review: harness hardening (explicit list pagination, T+1 meta-test, count against rows)

PR #39, branch `claude/project-thread-d7hblk` (head 3104985, diff `origin/main...HEAD` from aa4c739). Reviewer: security agent.
Scope: `backend/tests/` only (7 files): `harness/registry.py`, `harness/scenarios.py`, the two meta-test files and `testapp/`. No production code, no migration, no new dependency. Findings under review: R-H1, H3 and H4 of `S2-03-review.md`. R-V4 (zero-width characters) is out of scope, deferred to S2-05.

## Verdict: APPROVED WITH CONDITIONS (not blocked)

R-H1, H3 and H4 are closed as they were specified. No existing check became weaker; two became stricter. The new meta-tests fail for the right reason when the check they protect is removed.

The gap the author reported (an unproved `page_size_param`) is real and I reproduced it. It may be a follow-up: it existed before this PR, and none of the nine production list registrations can hit it silently.

Condition (does not hold up the merge): finding 1 must be a scheduled task, and must be Done before the first list endpoint whose view is not built on `catalog.views.ListMixin` is registered.

## Evidence

The review request said there was no test runner, so that the author's results could only be quoted. One was available, so I reran them in a scratch copy outside the repo, with its own virtualenv and a throwaway Postgres 16 bound to 127.0.0.1. All of it was removed afterwards. Apart from ruff and mypy, everything below is my own run.

| Check | Result |
|---|---|
| Full backend suite, Postgres 16 | 2260 passed, 4 skipped (matches the author) |
| Two meta-test files, SQLite | 66 passed |
| ruff and mypy | Clean, **author-reported**; not rerun |

### Mutations (each alone, both meta-test files, SQLite)

| Mutation | Meta-tests that fail |
|---|---|
| Drop page size T+1 | 2, one of them behavioural (matches the author) |
| Drop page size T | 5 (matches) |
| Remove the count-against-rows assertion | 2 (matches) |
| Remove the exactly-one registration rule | 1 (matches) |
| Allow both declarations | 1 |
| Allow neither declaration | 1 |
| Accept a blank reason | 1 |
| Remove the "list routes only" rule for detail routes | 1 |
| Disable the shape check in `assert_pagination_declared` | 1 |
| Remove "rises by exactly one" | 1 |
| Remove "shown equals `visible_count`" | 1 |

### Probes (`run_member_scenarios`, SQLite)

| Probe | Result |
|---|---|
| Boundary-leaking list (`>`), `page_size_param="per_page"` or `""` | **Passes: the leak is missed** (finding 1) |
| Boundary-leaking list (`>=`), `page_size_param="per_page"` | **Passes: the leak is missed** (finding 1) |
| Each of the 9 production lists, `page_size_param="per_page"` | All 9 fail, so the mistake is loud |
| Boundary-leaking list that silently clamps the page size to 2, 3, 5, 8, 12, 20 or 30 while the registration says 100 | All fail |
| Bare array cut at 50 rows, leaking "has more" header, false `unpaginated_reason` | **Passes: the leak is missed** (finding 2) |
| Same, cut at 2 rows | Fails |
| `{"items": [...], "has_more": ...}` with an `unpaginated_reason` | Fails: "cannot read a row count" |

## Are the findings closed?

- **R-H1: closed as specified.** `Endpoint.__post_init__` (registry.py:139-150) requires exactly one of `page_size_param` or a non-blank `unpaginated_reason` on a list, and refuses both on a detail route. An omission can no longer skip the boundary check. All 9 production lists declare `page_size` and 100, which matches `catalog/pagination.py`; none uses `unpaginated_reason`. A false declaration is a separate matter: findings 1 and 2.
- **H3: closed.** `BoundaryAtLeastLeakWidgetViewSet` leaks with `>=`. The test shows that size T alone misses it and that T and T+1 together catch it, and it matches the leaking header by name (`x-full`).
- **H4: closed.** `visible_in_list` compares `count` with the rows. The meta-test matches the exact message ("says count=1 but shows 0 rows"), so an unrelated failure cannot satisfy it.

## Did an existing check become weaker?

- **`visible_in_list` (scenarios.py:400-418): stricter.** It returned `count` alone; it now returns the rows and requires `count`, when present, to agree. A body with `count` and no `results` was accepted and is now refused. Cursor pagination, which has no `count`, behaves as before. The rule needs a page that fits every row. The only caller, `_own_list_count`, asks for T and then T+1, which is enough when the parameter is honoured.
- **`assert_pagination_declared` (:443-458): logic unchanged.** Only the docstring and the message changed. It still runs for every member role.
- **`Endpoint.__post_init__`: stricter.** The new rules are additions; every earlier rule is still there.
- **Edited older tests:** they only gained the now mandatory `unpaginated_reason`. The renamed `test_h1_a_paginated_list_that_claims_to_be_unpaginated_fails` keeps its three steps.

## Findings

### 1 (Medium, follow-up; pre-existing): a declared `page_size_param` is never proved to be the one the view reads

`backend/tests/harness/scenarios.py:392-396`, `:421-427` and `:493-502`; `backend/tests/harness/registry.py:139`.

If the view ignores the declared parameter, every "boundary" request returns the default page. It answers 200, so the vacuity guard at :499 is satisfied, and the all-tenant total never crosses the page size. The positive control also passes while the victim owns no more rows than the default page holds. The list then passes with F1 not exercised, which is the outcome R-H1 set out to prevent. An empty string is accepted as a declaration too.

Why it can follow:

- It is not a regression: the same misdeclaration passed before this PR.
- No current route is exposed. `ListMixin.list` (`catalog/views.py`) refuses unknown query parameters with 400, so all 9 production lists fail loudly if misdeclared.
- The exposure starts with a list view that ignores unknown parameters, which is DRF's default behaviour. Hence the condition in the verdict.

Fixing it in this PR is also fine; it is a few lines.

Required fix (`backend-dev`):

1. In `assert_list_independent_of_victim`, after the victim row is seeded and when `page_size_param` is set, request the victim's list with a page size of `shown_after - 1`. Require 200 and exactly that many rows, and require `shown_after >= 2` so the proof cannot be empty.
2. Refuse a blank `page_size_param` at registration.
3. Add a meta-test that registers `boundary-widget` with `page_size_param="per_page"` and expects the new message.

I tried step 1 in the scratch copy. It refused all three misdeclared probes, and both meta-test files and `test_cross_tenant_endpoints.py` (every production route) still passed.

### 2 (Low, follow-up): an `unpaginated_reason` is taken on trust when the response is a bare array

`backend/tests/harness/scenarios.py:430-440` and `backend/tests/harness/registry.py:86-90`.

A future list can still pass vacuously if it returns a bare array cut at N rows, signals more rows by a custom header, and carries a false reason. The positive control catches it only when N is smaller than the victim's row count in the test world. The new docstring states this limit honestly, and R-H1 asked only for an explicit, reviewed choice, so this does not reopen it.

Required fix (with finding 1): add a test that pins the set of production list endpoints that use `unpaginated_reason`, empty today, so that adding one is a visible change. Any PR that adds one needs a security review of the view's queryset for a slice or limit.

### 3 (Info): the page number parameter is fixed as `page`

`backend/tests/harness/scenarios.py:394-395` and `:495`. A limit-offset or cursor list would ignore `page=2`, so its second page is not compared at the boundary; the first page still is. No such list exists. Make the name a registration field when the first one is added.

## Can a future list endpoint still pass vacuously?

Not by omission. By a wrong declaration, yes, in the two ways above: a `page_size_param` the view ignores (finding 1), or a false `unpaginated_reason` on a truncated bare array (finding 2). The limit already documented in `scenarios.py` also remains: a threshold the test world never reaches cannot be detected.

## Actions

| Finding | Severity | Owner | When |
|---|---|---|---|
| 1 | Medium | backend-dev; scrum-master opens the task | Before the first list endpoint not built on `ListMixin` |
| 2 | Low | backend-dev | Same task |
| 3 | Info | backend-dev | With the first limit-offset or cursor list |

PR #39 is **not blocked**. It still needs the human's line-by-line review, as a Security-critical task.
