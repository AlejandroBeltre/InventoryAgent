# Security review: S2-20 auth lock-order deadlocks (fix for S2-02 finding F12)

- PR: #29, branch `task/S2-20-mfa-lock-order`, commit `1921806`. Review level: Security-critical (token refresh and MFA proof logic).
- Method: read the whole diff (tokens.py, mfa.py, views.py, mfa_views.py, locking.py, catalogues, three new test files), ran the PR race tests on postgres:16-alpine at 40 iterations in six timing modes, wrote my own races, mutated the code, tried to evade the AST test. Scratch worktree and throwaway container (port 55473) removed. No code modified.

## Verdict: APPROVED (the F12 fix works; one remaining inversion, F1 below, is Medium and must be fixed before the first deploy, it does not block this merge)

The PR does what it says: the five scenarios no longer deadlock, the stamp-after-lock change is correct, reuse detection is intact, and nothing was changed beyond locking and the new `token_revoked` code. I did find one deadlock the PR does not cover and whose existence contradicts the lock order the PR documents (F1). It is not introduced by this PR (it exists since S2-02), it fails closed, and it needs a small follow-up, so I do not block.

## What I ran

| Check | Result |
|---|---|
| The five race tests at 40 iterations, six timings: no sleep; 0.15 s before the refresh insert (the PR's); 0.1 s after the family lock; 0.05 s before the family lock; 0.1 s before the MFA-policy read; random 0 to 0.08 s before and after four functions | 6 of 6 timing modes passed, no deadlock, no raw error, no hang. Invariants held: after enrolment only the enrolling family is live; after disable no live record keeps a stamp (including the rotated-in one); after password change or reset no old family survives. |
| Mutation: `clear_mfa_stamps` without the token-row lock | Caught (`test_disable_versus_refresh` fails). |
| Mutation by the builder (plain `select_for_update` in `lock_user`) | Reported 4 of 5 race tests plus the AST test fail; I did not repeat it. |
| `test_token_revoked_by_enrolment`, `test_lock_order`, `test_mfa_hardening`, `test_mfa_races` on Postgres | 53 passed. |
| i18n | Both `.po` keep every msgid of main (nothing lost) plus the one new msgid; `.mo` counts equal `.po` counts (55 each) and the new string translates in both languages. |
| My own race: MFA disable and recovery-code regenerate versus a login second step (`mfa/verify`) | Deadlock, see F1. |

## Findings

### F1. Remaining lock-order inversion: `mfa/verify` takes the credential or recovery rows first and the user row last. Severity: Medium (availability of login and of two MFA settings; fails closed, no bypass). Required before first deploy.

`mfa_views.py:143-150` (`MfaVerifyView`): inside one transaction it runs `mfa.check_code` (`SELECT ... FOR UPDATE` on `MfaCredential`, and on `MfaRecoveryCode` for a recovery code), then `tokens.issue_token_pair`, then `User.objects.filter(pk=...).update(last_login=...)` (line 149). That UPDATE takes the user row `FOR NO KEY UPDATE` after the credential rows are held. `mfa.disable` and `regenerate_recovery_codes` take the user row first (`lock_user`), then delete the credential or recovery rows. Opposite order, so a cycle: the PR's stated order "(1) user row, (2) token rows, (3) anything else" is violated by the verify path (credential before user). The same pattern is in the forced-enrolment login (`mfa_views.py:250`) but there the user row is taken first (`confirm_enrolment`), so that one is fine.

Reproduced on Postgres with a 0.15 s pause before the token insert in the verify transaction: MFA disable versus verify with a TOTP code: 4 of 25 runs ended with `OperationalError: deadlock detected` (HTTP 500 for the loser). Regenerate versus verify with a recovery code: 1 of 25. Without the pause the window is milliseconds wide, so this is rare in practice, but it is the same class of bug as F12 and the PR's test file does not include it.

Required fix (backend-dev): call `locking.lock_user(user.pk)` as the first statement of the transaction in `MfaVerifyView` (before `check_code`), so the order is user, credential, tokens; or move the `last_login` update out of that transaction. Do the same check for `MfaStepUpView` (it does not touch the user row today, so it is fine, keep it that way). Add two race tests (disable versus verify with TOTP, regenerate versus verify with a recovery code) to `test_auth_lock_races.py`, and extend the documented order in `locking.py` to name the credential and recovery rows explicitly (rank 3 is "everything else", but an UPDATE of the user row from inside that rank is the trap; add the rule "never UPDATE the user row after locking rank 3 rows without having called `lock_user` first").

### F2. The AST test is a tripwire, easy to evade. Severity: Low.

`tests/test_lock_order.py` matches only a receiver whose source text contains `User.objects` or `get_user_model`. I confirmed the scanner does not see: a queryset held in a variable, `User._default_manager`, `U = get_user_model(); U.objects...`, `apps.get_model(...)`, an import alias, `self.model.objects`, `Membership.objects.select_related("user").select_for_update()` or `of=("user",)` (these lock the joined user row with a full FOR UPDATE), raw SQL `FOR UPDATE`, and cursor SQL. It does flag `**kwargs`, `no_key=False` and `no_key=<variable>`. No such call exists today (I grepped every `select_for_update` in the backend: user lock only in `locking.py`; the other callers lock `MfaCredential`, `MfaRecoveryCode`, `RefreshTokenRecord`, `Membership` without joins, `Tenant`, and `catalog` items with `of=("self",)`). Recommended hardening, not required: pin an allowlist (file and count) of every `select_for_update` and every `FOR ` in raw SQL in the backend, so any new row lock needs a reviewed, documented line; and ban `select_related`/`of=` on locked querysets. The real protection against regressions is the Postgres race tests, which do catch a wrong mode (mutation above).

### F3. `token_revoked` tells a token holder that the user enrolled MFA. Severity: Info (accepted).

A live refresh token of a family ended by enrolment answers `token_revoked`; one ended by logout or reuse answers `token_reuse_detected`; one refused by policy answers `mfa_required_relogin`. The distinct codes tell only the holder of a genuine signed refresh token something about that token's own history (that its owner enrolled MFA). It cannot distinguish users, needs a valid token, and the attacker already holds the session. No reuse event is written for it, which is correct (nothing was replayed), but it means a thief probing a session killed by enrolment is not logged; acceptable because the session is dead and the enrolment itself is audited (`mfa.enroll_confirmed`).

### F4. Password change or reset versus refresh may still answer `token_reuse_detected` for a family the change revoked. Severity: Info (builder gap, agreed out of scope).

Misleading code, no event for already-revoked families, no security effect.

### F5. A future change of the user's e-mail will need the full lock. Severity: Info.

`email` is a unique column, so an UPDATE that changes it takes `FOR UPDATE` (not NO KEY UPDATE) and would reintroduce the conflict with the token insert. No code does this today. Whoever adds change-email must follow the lock order and add a race test (note for the account settings task).

## Answers to the brief

(a) Races: see the table. I found no deadlock, lost update, token without proof when MFA is required, family surviving enrolment, or stale stamp after disable in the five PR scenarios, across six timing modes. The residual login-versus-enrolment case from the S2-02 re-review is unchanged (a login whose hook ran before enrolment committed holds a family without proof; its first refresh is refused; exposure at most the 10-minute access token). One timing mode could not be covered by the PR's design and is F1.

(b) Paths that lock rows, as I enumerated them: user row NO KEY (`lock_user` in MFA writers and reset confirm; implicit UPDATE in password change, `invalidate_all_tokens`, login `last_login`, `token_valid_after`); token rows (`revoke_family`, `revoke_all_for_user`, `revoke_other_families`, `clear_mfa_stamps`, `rotate_refresh`, all through `_lock_rows`; `stamp_current_login` updates one row by jti); credential and recovery rows (`check_code`, `begin`, `confirm`, `reencrypt_all`); membership, tenant rows (`services._lock`, `set_require_mfa_for_all`, ordered by pk, separate from the auth flows); throttle rows (atomic counters, never held across other locks). All are consistent with user, then tokens, then others, EXCEPT the verify path of F1. Refresh never takes the user row for update (it only inserts a child row, FOR KEY SHARE, which does not conflict with NO KEY UPDATE), and `rotate_refresh` now reads the stamp and policy inside its transaction after the family lock; the policy reads take no locks, so no new edge. Step-up takes credential then one token row; `disable` takes credential then all token rows in the same direction; no cycle. Token purge runs inside issue transactions on expired rows only, taking no extra order.

(c) Reuse detection: a rotated token replayed (also after enrolment) is `token_reuse_detected` and the family is revoked (PR tests, plus my race passes). `_ended_by_enrolment` requires `rotated_at is None`, so rotation history decides: an attacker cannot turn a replay into `token_revoked`, and cannot trigger enrolment revocation without enrolling the victim (which needs the password, F3 of S2-02). A concurrent double use of one live token still loses the conditional UPDATE, re-reads, finds `rotated_at` set and gets reuse. One subtle ordering: a refresh that races with enrolment and runs the in-transaction proof check after the revoke sees no live rows, so it may answer `mfa_required_relogin` instead of `token_revoked`; both are typed refusals and clear nothing dangerous.

(d) AST test: F2.

(e) i18n: complete, see table.

(f) Behaviour change beyond locking: the only changes are the `token_revoked` code and message, the stamp read and policy check moving under the family lock, and `mfa_required_relogin` now rolling back an empty transaction (it holds the family row locks for the length of one request; the endpoint is throttled per IP, so this cannot be turned into a lock-hold attack). No other behaviour changed in `tokens.py`, `mfa.py`, `views.py`, `mfa_views.py`.

## Human items

None new. Unchanged from S2-02: decisions F3 (forced enrolment on the password alone), F4 (replace authenticator and admin reset), production `MFA_ENCRYPTION_KEY` and its backup, lockout policy (S2-01 F6).

## Later tasks

- Follow-up to S2-20 (backend-dev, small): F1 with two race tests.
- Account settings task: F5 (lock order for change-email).
- Optional hardening of the lock-order test: F2.

---

# Re-review of the F1 and F2 fixes (commit `cebed96`, diff `1921806..cebed96`)

Method: read the delta (`mfa_views.py`, `locking.py`, `test_lock_order.py`, `test_auth_lock_races.py`; the delta also contains the merge of S2-19, whose parser and tests are reviewed in `S2-19-review.md` and are out of scope here), re-ran the three new races at 60 iterations, ran my own matrix of eight race combinations with random pauses inside `check_code`, `lock_user`, `issue_token_pair` and `_lock_rows` (30 runs each, 240 races), mutated the fix, and tried to evade the new scanner. Postgres 16 on port 55475 and the scratch worktree are removed. No code was modified.

## Verdict: APPROVED. F1 and F2 are closed (F2 with the limits below).

## F1: closed

- `MfaVerifyView` now calls `locking.lock_user` first in its transaction (`mfa_views.py:145-148`), so the order is user row, credential and recovery rows, token insert, `last_login`. The throttle gates (`_ip_gate`, `_account_gate`) still run before the transaction, so every attempt is still counted before the code is checked and atomically, exactly as before; the user lock is taken after counting, so it cannot refund or skip an attempt.
- Races: the three new tests passed at 60 iterations each (disable versus verify with TOTP, regenerate versus verify with a recovery code, verify versus verify of one code with exactly one 200 and one 401 `invalid_mfa_code`). Mutation: removing the lock call makes both writer-versus-verify tests fail, and the new per-function scanner test fails too.
- My matrix (random 0 to 0.06 s pauses before and after the four sensitive calls, writers starting at random offsets): disable+verify, regenerate+verify with a recovery code, step-up+disable, step-up with a recovery code+regenerate, password change+verify, verify (TOTP)+verify (recovery code), disable+verify+refresh, step-up+refresh+disable. 240 races: no deadlock, no 5xx, no raw exception; every outcome a typed 200, 400, 401 or 409.
- Remaining inversions among verify, disable, regenerate, enrolment confirm, step-up, login hook, password change and reset, logout, refresh: none found. Enrolment confirm (both forms) and `disable`/`regenerate` take the user first; step-up takes credential then one token row and never updates the user row (disable takes credential then token rows, same direction); plain login holds no credential lock when it updates `last_login`; refresh takes token rows then only a child insert (FOR KEY SHARE, no conflict).
- Outcome changes: a verify for a user deactivated between challenge resolution and the lock now returns the existing `token_invalid` 401 and issues no token (the attempt was already counted); unreachable otherwise because `resolve_challenge` already loads only active users. No enumeration change: still needs a signed, unexpired, unconsumed challenge, and wrong, reused and unknown-state codes keep one body. Contention: concurrent verifies of one account now queue on the user row instead of the credential row; they are bounded by the account and IP counters (5 and 20 per window), so no new denial of service.

## F2: closed with limits (Low, accepted)

`test_row_lock_allowlist` pins the number of `select_for_update` attributes and raw `FOR UPDATE/SHARE` strings per file (locking.py 1, mfa.py 5, services.py 3, tokens.py 1, catalog/views.py 1) and fails on any other file, so a new row lock cannot appear unreviewed; `of=` is only accepted as `("self",)` in `catalog/views.py`. This closes the evasions I listed (variable querysets, aliases, `_default_manager`, `self.model`, `select_related("user")`, raw SQL in strings): any of them still contains `select_for_update` or a `FOR ...` literal, so the count changes. Residual evasions: a lock taken by a new call in a file already in the list that keeps the file's count equal (replace one lock with another), SQL assembled from fragments (`"FOR " + "UPDATE"`), and `Model.objects.filter(...).update()` or `.save()` which take row locks implicitly and are not counted (the implicit user UPDATE lock is the design, documented).

The per-function scanner is a tripwire, not proof. I tested it: it flags the old verify shape and a `lock_user` called after `check_code`. It does not flag: `user.save()` after `check_code`, an UPDATE hidden in a helper call (for example `invalidate_all_tokens`), `async def`, an alias other than `User.objects`, and a token-row lock through `_lock_rows` (only `select_for_update` and `check_code` count as lockers, although the message says token rows). A bare `lock_user(...)` call (imported by name, not `locking.lock_user`) is not recognised as the lock, which would cause a false positive, not a miss. The Postgres race tests are the control that matters, and they cover the paths that exist. Do not treat a green scanner as proof of lock order; recommended (not required): extend the locker list with `_lock_rows` and `revoke_*`, and recognise `ast.Name` calls.

## Other

- The review report is on the branch (`docs/security/S2-20-review.md`, a copy of the first version; this section is only in the main checkout and will arrive when the coordinator syncs).
- No new human items. Unchanged: S2-02 decisions F3 (forced enrolment on the password), F4 (replace authenticator and admin reset), the production `MFA_ENCRYPTION_KEY` and backup, lockout policy.
- Later tasks: F5 (change-email must follow the lock order) as before; scanner extension above is optional.
