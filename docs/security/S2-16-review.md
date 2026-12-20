# S2-16 security review: last-admin concurrency test (PR #21)

Reviewer: security agent. Scope: `backend/tests/test_membership_concurrency.py` on `origin/task/S2-16-last-admin-concurrency` (tests only, no production code). Closes gate G2 / finding F5 of `S1-12-review.md` if the findings below are addressed.

## Verdict: APPROVED (no blocking finding)

Two Medium findings (F1, F2) make the test weaker than it looks against two specific guard regressions. They do not make the test wrong, and the test does catch the regressions G2 was written for (lock removal, lock-order inversion, bootstrap race). Fix F1 and F2 in this PR if cheap (a few lines, no new infrastructure). Otherwise record them as follow-ups. I do not block on them.

## Method

Throwaway `postgres:16-alpine` on port 55467. I ran the PR test file from a scratch worktree. All edits to `accounts/services.py` were mutations in that scratch worktree. They were reverted, the worktree was removed and the container was deleted. No repo files were touched.

Results:
- Clean run on PostgreSQL with `CI=1`: 8 passed in 27 s. Full backend suite on the same database: 772 passed, 5 skipped, 74 s. The committed rows did not pollute other tests.
- SQLite with `CI` unset: 1 passed, 7 skipped with the visible reason.
- SQLite with `CI=1`: the guard test fails and the 7 race tests are skipped. This is as intended (point 4).

## Mutation results (15 iterations, my own runs)

| Mutation in `services.py` | Result |
|---|---|
| Remove `select_for_update()` from `_lock` | CAUGHT. `mutual_demote` fails on the first iteration: both calls succeed. |
| Lock the actor row first, then the rest (second query) | CAUGHT. 6 of 7 fail with the mapped deadlock on iteration 0 or 1 (`MembershipConflictError`). |
| Remove `select_for_update()` on the tenant row in `bootstrap_membership` | CAUGHT. Both bootstraps succeed. |
| Remove `.order_by("pk")` | NOT caught (8 pass). |
| `.order_by("-pk")` (consistent descending order) | NOT caught. Correctly so: a consistent order is safe. |
| Lock only actor and target (drop the admin set) | NOT caught. |
| Build the lock set without the actor-row clause | NOT caught. |
| Drop `not mine.is_active` from the actor check | NOT caught (see F1). |
| `_guard_last_admin` weakened to `len(admins) <= 0` (guard never fires) | NOT caught (see F2). |

I confirmed the builder's claims: the select_for_update mutation and the actor-first mutation are caught, and the `order_by` removal is not.

The actor-first mutation is the evidence that the threads really overlap. Mapped deadlocks only occur when both transactions hold their first lock at the same time. The `Barrier` therefore does produce overlap inside the lock window, at least often enough to expose an ordering bug on iteration 0 or 1.

## Findings

### F1 (Medium): a loser raising `LastAdminError` is accepted, so an inactive actor can slip through
`backend/tests/test_membership_concurrency.py:96` (`_LOSERS`) and `:79-81` (tuple use in `Scenario.loser_errors`).

In every two-admin scenario (mutual demote, deactivate, remove, demote vs deactivate, remove vs demote), the only legitimate loser error is `ActorNotAdminError`. After the winner commits, the loser re-reads under lock and finds its own actor demoted, deactivated or removed. All 150 observed losers in those scenarios were `ActorNotAdminError`. Allowing `LastAdminError` (and `MembershipConflictError`, which is asserted to be zero separately) lets a regression pass for the wrong reason. Evidence: I removed the `not mine.is_active` re-check. A deactivated actor then passes the actor check and is stopped only by `_guard_last_admin`. The test still passed, and an inactive admin acting with only an unrelated guard left is exactly the stale-actor bug the "re-read from DB" design prevents. With three or more admins that guard would not fire and the deactivated admin could act.

Required fix: for the five two-admin scenarios set `loser_errors=(ActorNotAdminError,)`. Keep `NoChangeError` for the same-target scenario. Add one three-admin variant (admins A, B, C: A deactivates B while B deactivates C, or similar). In it the loser must be `ActorNotAdminError` and two admins must remain.

### F2 (Medium, scope statement): the last-admin guard and the admin-set lock are not independently exercised
Mutation `len(admins) <= 0` and the mutation "lock only actor and target" both pass. In a two-thread, two-admin race the actor-not-admin re-check under the row lock already refuses the loser. `_guard_last_admin` therefore never decides the outcome in these tests. It is tested by the sequential unit tests, not by this PR. This is not a defect of the PR. It is a limit on the claim "the test proves the guard holds under concurrency". What it proves is that the lock plus the actor re-read serialise the two calls.

Required fix: none to merge. State the limit in the module docstring or the PR. Optionally add a scenario in which the actor is not in the contested pair (admins A, B, C; A demotes B while C demotes A... or a non-admin-actor variant) so the guard and admin-set lock are reached.

### F3 (Low): `order_by("pk")` has no black-box test
Not caught, as the builder reported. PostgreSQL scans in pk order here. Accept as defence in depth. A tripwire is possible: assert the SQL of the locking query contains `ORDER BY` through `CaptureQueriesContext` in a non-concurrent test. Optional.

### F4 (Low): the guard test depends on the truthiness of `CI`
`test_ci_runs_the_concurrency_tests_on_postgres` reads `os.environ.get("CI")`. GitHub Actions sets `CI=true`, which is fine. `CI=0` or `CI=false` would still count as set (non-empty string), which is the safe direction. Nothing to fix.

### F5 (Low, informational): audit assertions are sound
`_judge` asserts `len(events) == 1`, an expected type, and that the tenant-scoped event list holds nothing for the refused call. A double-event bug (two events for one change, or one for the loser) fails. Each iteration uses a fresh tenant, so events from earlier iterations cannot mask this. One residual: the event type is only checked against the set of expected types, so in `demote_vs_deactivate` and `remove_vs_demote` the test does not check that the event type matches the call that won. The effect is low because the event is written in the same transaction as the change.

## Other review points (no finding)

1. Vacuity. The loser's error is the same whether the calls run in parallel or one after the other, so the outcome counters alone prove nothing about overlap. The mutation runs do: the unlocked version double-succeeds and the actor-first version deadlocks, so real interleaving happens. Assertions run in the main thread. Thread exceptions are stored by `BaseException`, a raw `OperationalError` fails the `isinstance(MembershipError)` check, and a `BrokenBarrierError` is recorded as an error and fails the one-winner check. A thread that is still alive after `join(60)` fails the test. Daemon threads stop the process hanging.
2. Isolation. Each thread closes its own connection in `finally`. `transactional_database` resets the schema in a `finally`, so the cleanup also runs on failure. A refused reset aborts the session instead of masking the failure. The full suite passed after these tests ran, so there was no cross-test pollution. xdist is not installed, so parallel behaviour is not applicable. Cost is one migrate per test (8 tests, 27 s total with 30 iterations).
3. Guard test (point 4). Confirmed on SQLite: it fails under `CI=1` and the race tests skip with the reason `S2-16 needs PostgreSQL row locks`.
4. Not covered (as the builder stated): `set_can_approve_risky`, `reactivate_membership`, `create_membership`, and HTTP-level races. Reactivation is the one that could resurrect an admin during a race. Track it as a follow-up task.

## Decisions

1. `MembershipConflictError` as a failure or an allowed loser: keep it as a FAILURE (current behaviour). With the ordered single lock a deadlock should never occur. A mapped deadlock means the lock order is broken (proved by the actor-first mutation), and treating it as an allowed typed loser would hide exactly the bug this task exists to catch. Production code still maps it for clients.
2. Iteration count: 30 per scenario is fine (about 27 s). The `S216_ITERATIONS` env var allows more. The mutations were caught within the first one or two iterations, so a nightly higher value is optional.

## Required before the human merges
- F1 (tighten the loser set; add one three-admin scenario). Small, in the test file only.
- State the F2 limit in the PR.
- File follow-ups for the race tests not covered (`reactivate_membership`, `create_membership`, `set_can_approve_risky`).
