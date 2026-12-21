# Security review: S2-02 TOTP MFA with step-up check

- PR: #26, branch `task/S2-02-totp-mfa`, commit `1739017`. Review level: Security-critical.
- Requirements: FR-A4, FR-F5, CLAUDE.md rules 1, 3, 5, 7, 8; S2-01 review hand-offs; S1-07, S1-12, S2-17 reviews.
- Method: read all 34 changed files, ran the PR tests (SQLite 137 MFA tests plus the changed existing tests; the five Postgres race tests on postgres:16-alpine), and ran my own attack tests in a scratch worktree (deleted afterwards, as was the throwaway container). No file outside `docs/security/` was modified.

## Verdict: BLOCKED (narrowly: one small fix, then re-review of that fix only)

I found no way to obtain an access or refresh token without a valid second factor, no way to use a challenge token outside its purpose, and no replay or race that spends a TOTP step, a recovery code or a challenge twice. The core design is sound and the builder's tests are real (they exercise the races on Postgres).

The PR is blocked on **F1** only: the production start-up check claims to refuse non-random MFA keys, but it accepts the publicly known development key and the key printed in the repo's own tests. F1 is a few lines. F2 to F4 are real residual risks that need a human decision and must be settled before the first deploy with real approvers; they do not block the merge. Everything else is Low or informational.

## What I tried and the result

| Attack | Result |
|---|---|
| Password only, MFA enabled: any token or refresh cookie? | None. 401 `mfa_required`, no `access_token`, no cookie, no `RefreshTokenRecord`. |
| Verify challenge sent to `me`, `status`, `step-up`, `disable`, `regenerate`, `logout`, `password-change`, `enroll/begin`, `enroll/confirm`, and as a refresh cookie | All 401 `token_invalid`. |
| Enrolment challenge sent to the same set | Reaches only `enroll/begin` and `enroll/confirm`; all others 401. Refused by `mfa/verify` (purpose). |
| Replay of a consumed enrolment challenge on `begin` and `confirm` | 401. |
| Enrolment challenge of user A with a code for user B's secret | 400, nothing activated. |
| Expired, consumed and garbage challenge on `verify` | Identical body `mfa_challenge_invalid` for unknown, garbage and expired-by-row (the signed-but-expired JWT path returns `mfa_challenge_expired`, which only a holder of a genuine token can see). No enumeration. |
| Correct password plus wrong codes | Locks the account (429 `account_locked`); right code and right password then both refused. |
| Re-login to reset the counter (new challenge per attempt) | Does not reset: the hook raises before `throttle.clear`, so each login costs a slot; locked after about two cycles. |
| TOTP replay: same step at login then step-up; older step after newer; same code twice | All refused; "an accepted step burns any older one" holds. |
| Code shapes: leading/trailing space, newline, Arabic-Indic digits, int, list, dict | All 400 at the serializer; ASCII digits only (`[0-9]`, `fullmatch`, `isascii`). |
| Recovery code: lower case without hyphens accepted; reuse refused; regenerate replaces the set | As designed. |
| Step-up with another login family's stamp, a stale stamp (6 min), a future stamp, after refresh rotation, after disable | Other family: not fresh. Stale: not fresh. Future: not fresh (fail closed). Rotation: keeps the proof. After disable: never fresh and stamps are cleared. |
| Parallel use of one TOTP step, one recovery code, one challenge, one enrolment (Postgres) | Exactly one winner each; the PR's `test_mfa_races.py` passes 5/5 on Postgres 16. |
| Role flip: approver demoted, MFA disabled, approver re-promoted | Allowed (policy is evaluated at that moment); re-promotion then forces enrolment with the password only (see F3). |
| Policy tightened (`require_mfa_for_all`) while a refresh token exists | Refresh returns 200 and the session keeps working without any MFA (F2). |
| `MFA_ENCRYPTION_KEY` with `DJANGO_DEBUG=0`: empty, all `A`, whitespace, no padding, previous key equal to active, weak previous key | All refused at start-up. Known-public keys and an empty or over-long key id are accepted (F1, F5). |
| Other token-issuing paths | `issue_token_pair` is called only from login, `mfa/verify`, enrolment-with-challenge, refresh rotation and password change (fresh-MFA gated). No admin site, no session login, no command issues tokens. Password reset issues no token. |

## Findings

### F1. The production key check accepts publicly known keys. Severity: Medium. Blocks merge.

`backend/config/settings.py:194-208` (`_bad_fernet_key`) only requires 43 base64 characters, 32 bytes and at least 12 distinct byte values. The development key at `settings.py:211` (`BwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyAhIiMkJSY=`, bytes 7 to 38) passes it, as does the key `fsPmMu9mPc_V7SE_9SknIYIp9z3MWRfiQZUcR-891cM=` printed in `tests/test_audit.py` and `tests/test_auth_settings_and_i18n.py`, and a counting sequence (`AAECAwQF...`). I ran all three with `DJANGO_DEBUG=0`: the app started. The comment on the dev key says it protects nothing, yet the start-up guarantee ("refuses to start unless the key is random") is false for the one key everyone can read. A production deployment that copies the dev or test key leaves every TOTP secret decryptable from a DB dump.

Required fix (backend-dev): refuse, when `DEBUG` is off, the dev key and both test keys by exact value (a module-level frozenset shared by the check and the tests), and any key whose bytes are an arithmetic sequence; keep the distinct-bytes rule. Add a test per refused value. A heuristic cannot prove randomness, so also say in the runbook note that the key must come from the generation command in the PR.

### F2. Existing sessions are not subject to policy, and enabling MFA does not end other sessions. Severity: Medium. Human decision 8; before first deploy.

`tokens.py:242` (`rotate_refresh`) never consults MFA. Demonstrated: after `set_require_mfa_for_all(True)`, a refresh token minted earlier still refreshes (200) and the new access token reaches `me` and `status` with `required: true, enabled: false`. The same holds for a user promoted to approver, and for a session stolen before the owner enrolled: enrolling does not revoke it, so the thief keeps data access for up to the 7-day chain cap. Approval itself is safe, because `has_fresh_mfa` needs an enabled credential, so such a session can never approve. The gap is "MFA required" for everything else.

Recommendation: do both, they are small. (b) `rotate_refresh` (and the access-token path is fine to leave) refuses a family that has no `mfa_verified_at` when `policy_for(user).required` or MFA is enabled, with a code the client turns into a new login. (a, partial) when `confirm_enrolment` succeeds through an access token, revoke every other family of that user. Do not revoke on every role change (needless logout).

### F3. Forced enrolment trusts the password alone (decision 5). Severity: Medium. Human decision; before the first real approver.

Someone who knows an approver's password and logs in before the approver enrols receives the enrolment challenge, binds their own authenticator (`enroll/begin` with the challenge asks nothing else, `mfa_views.py:182`) and from then on holds the only valid second factor. The real approver is then locked out (no reset, F4) and the attacker can approve in their name, which is exactly what rule 1 and FR-F5 exist to prevent. The window is from role assignment to first enrolment, and re-opens after any admin reset or role flip (verified: demote, disable, re-promote gives password-only enrolment again).

Recommendation: option (a), an admin-issued one-time enrolment link, as the target, because it needs no email provider. Until then, accept (c) only if the first approvers are onboarded in person, enrolment is done in the same sitting as the first password set, and the tenant admin watches `mfa.enroll_confirmed`. Option (b) once the email provider is chosen (then also email on every enrolment, recovery-code use and disable).

### F4. No path to replace an authenticator, and no admin reset (decision 9). Severity: Medium (availability of the approval function). Human decision; before the first real approver.

`begin_enrolment` raises `MfaAlreadyEnabled` when MFA is enabled (`mfa.py:262`) and `disable` is refused for approvers (`mfa.py:353`). So an approver who gets a new phone, with a working old device, cannot move to it; with a lost device they depend on recovery codes, and once those are gone only a database edit helps. Combined with F3, an admin reset must not be a password-only re-enrolment.

Recommendation: (1) a "replace authenticator" flow: step-up fresh, password again, new pending secret that replaces the old one only when the new code is confirmed (atomically, keeping recovery codes valid or regenerating them); (2) an admin reset service in `accounts/services.py`: `MANAGE_USERS`, not self, tenant row and user row locked, revokes the target's sessions, deletes credential and codes, audited, and re-enrolment through the admin-issued link of F3. The second-admin rule is optional for the MVP (the SOW does not require it); I recommend it only for resetting an approver.

### F5. Key id and window settings are not validated. Severity: Low. Backend-dev, same pass as F1.

- `settings.py:181`: `MFA_ENCRYPTION_KEY_ID` may be empty (accepted, tested) or longer than 32 characters (accepted at start-up; the first enrolment then fails with a database `DataError`). Require 1 to 32 characters of `[A-Za-z0-9_-]` at start-up.
- `step_up.py:39` (`_checked_window`) accepts any positive number. Cap it (for example 60 minutes) so a future call site cannot quietly make "fresh" mean "today". `MFA_STEP_UP_MAX_AGE_MINUTES` is a constant today, so there is no bounds problem now.

### F6. A sealed secret is not bound to its user row. Severity: Low (judged; optional hardening).

`mfa_crypto.py` seals only the secret, so an attacker with database write access can copy their own sealed secret and key id onto a victim's `MfaCredential` and then pass MFA as the victim. I judge the gain small: with write access the same attacker can delete the victim's credential, or set a password hash, or change roles, and still cannot forge tokens without `JWT_SIGNING_KEY`. Cheap defence in depth if wanted: seal `"{user_id}:{secret}"` and check the prefix in `open_sealed`; changes the format, so do it now or never (no data exists yet). A read-only attacker (backup, injection) learns nothing without the key; the DB holds ciphertext, key id, hashes of recovery codes only.

### F7. The `mfa_required` and `mfa_enrollment_required` 401 responses carry a bearer-like challenge without `Cache-Control: no-store`. Severity: Low.

Observed headers on the login 401 contain no cache directive (`token_response` and the enrolment responses do set `no-store`). POST responses are not cached by browsers or well-behaved proxies, so this is hygiene; add `no-store` in `post_password_hook` (via `AuthApiError` headers) for consistency with rule "never cache credentials".

### F8. Key rotation cannot be run without a Python shell. Severity: Low. Assign: backend-dev, then infra for the runbook.

`mfa.reencrypt_all()` (`mfa.py:498`) has no caller other than tests; the human cannot run it from Railway without a management command. Add `manage.py mfa_reencrypt` (prints the count; exit non-zero on `MfaCryptoError`) and an infra runbook entry: add the new key as active, move the old to `MFA_PREVIOUS_ENCRYPTION_KEYS`, run the command until it reports 0, then remove the old key.

### F9. Recovery-code use gives full power and nobody is told. Severity: Low (design note).

A recovery login stamps `mfa_verified_at` like a TOTP login, so with one recovery code and the password an attacker can regenerate codes and, for a non-required user, disable MFA (verified). That is the standard meaning of a recovery code, but `mfa.recovery_code_used` is only an audit row. When the email provider is chosen, send an email on recovery-code use, MFA disable and regenerate (S6-xx or the notifications task; not this PR).

### F10. Shared per-IP bucket. Severity: Info.

`mfa_ip` allows 20 operations per 15 minutes per IP across verify, confirm and step-up. Behind one office NAT, or if `AUTH_TRUSTED_PROXY_COUNT` is wrong (all users share the proxy address), a morning of approvers can exhaust it. Same class as `login_ip`; the human already must set the proxy count. No change required; revisit with real traffic.

### F11. Dependency and lock file. Severity: Info.

`cryptography>=43,<52` (Apache-2.0 OR BSD-3-Clause), transitives `cffi` (MIT) and `pycparser` (BSD-3-Clause): permissive, acceptable. No lock file exists for any dependency; the dependency-scan task already carries that (same note as PyJWT in the S2-01 review). `cryptography` is a compiled wheel: the Docker build must install a wheel, not compile (infra to confirm on the next image build).

## Answers to the questions in the brief

1. Login flow. No token path without the second factor. The hook runs after the password and before `issue_token_pair`; policy and credential are read from the database on every login; nothing is cached. The only stale-state windows are F2 (existing sessions) and a login that passes the hook milliseconds before a parallel enrolment completes (same consequence as F2). Password reset issues no token, and password change needs fresh MFA when MFA is on (I endorse this: it closes the S2-01 hand-off; the SPA must handle `step_up_required` there).
2. Challenge. Type `mfa_challenge` with the exact seven-claim set (no new claim); `JWTAuthentication` refuses it (tested on nine endpoints and the refresh cookie). `MfaEnrolAuthentication` tries the access token first, then an ENROLL challenge only, loaded with a user and row match, not consumed, not expired, `token_valid_after` honoured; verify purpose is refused there, enrol purpose is refused at `verify`. Single use is a conditional UPDATE in the login transaction, so a lost race rolls back the TOTP step too. Brute force of the signed token is infeasible; guessing codes against a held challenge is bounded by F-lockout below. One accepted detail: `consume_challenge` does not re-check expiry (milliseconds after authentication).
3. TOTP. RFC 6238 and RFC 4226 vectors pass; stdlib `hmac.compare_digest` over all three steps with no early exit; ASCII digits only; leading zeros preserved by `zfill`; replay by `last_used_step` conditional UPDATE under the row lock, proven on Postgres. UX note: a code with surrounding whitespace is rejected (400, uncounted); the SPA must trim.
4. Secret storage. See F1, F5, F6, F8. Fernet with key id per row, explicit key map, tamper and unknown id raise `MfaCryptoError` (no fallback), a failure is a loud 500 rather than a login without MFA. No logger is used anywhere in the new code; the secret appears only in the one `enroll/begin` response, which sets `Cache-Control: no-store`; audit payloads cannot carry it (allowlist below).
5. Recovery codes. 80 bits from `secrets`, base32 (A-Z, 2-7), 16 characters, per-code 16-byte salt, HMAC-SHA-256, `compare_digest` over every unused row with no early exit, single use by conditional UPDATE, regenerate deletes and recreates in one transaction under the user lock, response `no-store`. Guessing is throttled by the shared account and IP counters on every path that accepts a recovery code (`verify`, `step-up`). Enrolment confirm accepts TOTP only.
6. Lockout. Attempts are counted before the check on `verify`, `step-up` and `enroll/confirm` (account counter `login_account` plus `mfa_ip`), failures call `register_failure`, success clears. A new challenge per attempt does not help (each needs the password and a login slot). Realistic guessing rate with a stolen password is about four codes per 15 minutes per account, three valid codes in a million each: roughly 0.1 per cent per day, and it locks. Decision 7 (account-wide lock as a denial of service): the new exposure is no worse than F6 of S2-01, because it needs the password; I recommend keeping the shared counter and deciding F6 once for both (my S2-01 recommendation stands: per account and IP, or progressive back-off). Step-up and enrol failures by someone holding only an access token can also lock the account; same trade-off.
7. Step-up. Design is adequate for FR-F5 as a building block: stamp on the login family in the database (never in a token), newest stamp over the family, credential enabled now, not in the future, window default 5 minutes, fail closed, a user without MFA can never pass, disable clears stamps. Items for later tasks below. A recovery code satisfies step-up like a TOTP code; acceptable.
8. Policy. Approver role (elevated approver is the same role plus a flag) and `require_mfa_for_all` read per use; `set_require_mfa_for_all` is `MANAGE_SETTINGS`, locks the tenant row, audits once, no HTTP surface. No user can weaken policy by themselves. An admin can demote then promote an approver, which re-opens password-only enrolment (F3); role changes do not lock the user row, so a concurrent `disable` and role change can end with an approver without MFA, which is safe (forced enrolment at next login, never fresh). Tenant switch is not applicable: one tenant per user is a database constraint. Admin is not forced to MFA unless the setting is on (decision 10): acceptable for FR-A4, but I recommend the human consider requiring MFA for admins too, since an admin can promote approvers.
9. Audit. Twelve event types, each with a fixed key set in `audit/payloads.py`; the vocabulary pin test lists exactly the new keys (`purpose`, `method`, `remaining`, `codes_issued`, `count`) and still rejects names that look like secrets; values are fixed words and integers, so no code, secret, hash or URI can enter. Events are written in the transaction of the change; failed attempts in their own atomic block before the response (S2-01 pattern). Failure events are bounded: each needs a counted slot, so at most five per account per window plus one lock event, far better than S2-01 F4, because every actor is already password- or token-authenticated. No event for an invalid or expired challenge: acceptable (a forged token has no attributable user; an expired one has low value). Tenant log when the user has an active tenant, platform log otherwise (platform log is append-only per S2-17).
10. Harness and tests. The seven routes are allowlisted with a written reason; that is right, since they read and write only per-user tables listed in `TENANT_EXEMPT_MODELS` beside `RefreshTokenRecord` and accept no user or tenant id; `test_mfa_api.py` covers the cross-user cases. The permission pin test gained the seven routes (regenerate asserted separately with `[TenantRequired, FreshMfa]`). I diffed the four changed existing tests: all changes extend (new vocabulary, new required production variable, new pinned routes); none weakens an assertion. Note the production tests reuse a public key, see F1.
11. Migrations. `accounts.0008` adds a nullable column and three new tables; `tenants.0002` adds a boolean with a constant default (`ADD COLUMN ... DEFAULT false NOT NULL`, then drop default): metadata-only on Postgres 11+. I generated the SQL and applied both to Postgres 16. No long lock. `makemigrations --check` clean per the PR.
12. i18n and enumeration. Twelve new strings in both `.po` files, both `.mo` rebuilt, staleness tests pass (198 passed in the settings, tenant-context, audit, crypto tests). Wrong code, reused code and wrong credential state give the same body `invalid_mfa_code`; invalid challenges share one body. The authenticator label shows `MFA_ISSUER` (default "Inventory Engine"), an environment value, not a UI string.

## Human-only items

- Production `MFA_ENCRYPTION_KEY`: generate it with the command in the PR, never reuse the dev or test key (F1), never equal to `DJANGO_SECRET_KEY` or `JWT_SIGNING_KEY`; store a sealed backup (losing it disables every authenticator). Keep `DJANGO_DEBUG=0` on every Railway environment, including staging, or the public dev key is used.
- Decisions 1 to 10 with my recommendations:
  1. Fernet with a key id per row: accept (simple, authenticated, rotation works; add F8 command).
  2. HMAC-SHA-256 for recovery codes: accept (80 bits of entropy; PBKDF2 would add cost with no security gain).
  3. `401` for the challenge: accept (clients branch on `code`).
  4. Password asked again at enrolment from a session: accept.
  5. Forced enrolment on the password alone: do not accept for production; choose option (a) (F3).
  6. One step each side, a step is spendable once, a future step burns the present: accept.
  7. Account-wide lockout: accept, decide together with S2-01 F6.
  8. Policy changes and existing sessions: choose both (b) and revoking other families on enrolment (F2).
  9. Replace and admin reset: build both before the first real approver (F4); not blocking the merge.
  10. Approver role plus the tenant setting: accept; consider also requiring MFA for admins.
- The production audit/application database role must still be granted no UPDATE or DELETE on the audit tables (unchanged by this PR; verify at deploy).

## Items assigned to later tasks

- S5-03 (approve and reject): apply `step_up_required` (or `FreshMfa`) to approve and reject; decide the window for approvals (5 minutes lets one proof cover several approvals; recommend a shorter window for approval, and for risky POs a proof consumed by use); the step-up proof is bound to the login, not to the proposal hash, so the hash binding and the different-user rules must live in the approve endpoint (rule 1). Add a test that a user without MFA and a user whose MFA was disabled get `step_up_required`.
- Settings task (admin screen for `require_mfa_for_all`): add the HTTP endpoint behind `MANAGE_SETTINGS`, cross-tenant harness entry, and a visible warning that existing sessions follow F2.
- S6-01 (SSO): SSO sign-in must run `AUTH_POST_PASSWORD_HOOKS` (or an equivalent) so SSO accounts of approvers still meet MFA, unless the human decides the identity provider's MFA suffices; that is a decision to put in the S6-01 PR.
- Notifications and email task: F9 emails; also an email on enrolment (F3 option b).
- Dependency scan task: lock file for `cryptography`, PyJWT and the rest (F11).
- Frontend: trim whitespace from codes; handle `step_up_required` on password change; no screens before the design is approved.

## Required before merge

1. F1 (fix, then I re-review that diff only).

## Required before the first deploy with real approvers

2. F2, F3, F4 (human decisions, then backend-dev), F5, F8.

## Recommended, not blocking

3. F6, F7, F9, F10.

---

# Re-review of the fixes (commit `60c9ebd`, diff `1739017..60c9ebd`)

Method: read the whole diff, started the app with DEBUG off against 20 key values, ran the PR tests on SQLite and Postgres 16 (321 passed in the MFA, hardening, races, settings and audit files on Postgres), and ran my own attack tests and concurrency races in a scratch worktree and a throwaway postgres container (both removed). No code was modified.

## Verdict: APPROVED (F1 closed; one new Medium finding F12 must be fixed before first deploy, it does not block the merge)

## Status of the earlier findings

| Finding | Status | Evidence |
|---|---|---|
| F1 public keys accepted | Closed | Started with `DJANGO_DEBUG=0`: refused are the dev key, all three test keys, counting up and down from any start, steps of 2 and 3, constant, repeated 8/16-byte blocks and two identical halves, the dev key re-encoded with the standard base64 alphabet, whitespace-padded keys, a key equal to `JWT_SIGNING_KEY`, a key equal to `DJANGO_SECRET_KEY`, and the same bad keys as a previous key. A random key is accepted. The repo-wide search found exactly four Fernet-shaped literals in history (dev key plus three test keys); all four are in `MFA_PUBLIC_KEYS`, and `test_no_fernet_key_literal_in_the_tests_can_pass_production` pins that going forward. |
| F2 existing sessions | Closed | See below. |
| F5 key id and window limits | Closed | Key ids 1 to 32 `[A-Za-z0-9_-]` checked at start-up for the active and previous keys (tested for `""`, 33 characters, space, `!`, `é`); the setting must be in (0, 60]; decorator and permission cap at 60 (tested with `0`, `-1`, `60.5`, `61`, `True`). |
| F6 binding | Closed | See below. |
| F7 no-store | Closed | `Cache-Control: no-store` and `Pragma: no-cache` verified on the two login 401s (through a new `AuthApiError` headers hook in the exception handler), `enroll/begin`, `enroll/confirm`, status, step-up, regenerate and refresh. |
| F8 rotation command | Closed | See below. |
| F3, F4, F6 (S2-01), F9, F10, F11 | Unchanged, human or later tasks (see the end). |

## Attacks on the changes

### Key validation (F1)
Residual, accepted and stated by the builder: the check is a heuristic. It still accepts ASCII-text-like keys with 12 or more distinct bytes (for example the letters `abcdef...EF`), a count-up followed by a count-down, and the SHA-256 of a common word. None of these is in this repository and none is a plausible choice for someone who runs the generation command from the PR. The runbook must say "generate with the command, never type a key". No change required.

### Refresh without MFA proof (F2)
- Family without proof, MFA now enabled: 401 `mfa_required_relogin`, nothing revoked or rotated, the cookie is kept. Another family of the same user that holds a proof does not help (the stamp is read per family). Another user's stamp cannot help. A garbage or expired cookie still gets `token_invalid` first, so the new code is visible only to the holder of a genuine, signed refresh token: no existence leak, and it cannot be used to lock out a user who has not been given a token.
- The proof really travels: the newest stamp of the family is copied into each new record (I rotated three times and deleted every rotated record, as the purge would; the proof survived). The stamp keeps its original time, so rotation does not make a proof "fresh": a 3-day-old proof still lets the session refresh (by design, the proof is "this login did MFA") but `step_up.fresh` stays false (verified).
- After `disable`, stamps are cleared and a not-required user keeps refreshing (verified); a required user cannot disable.
- Enrolment ends other sessions. From a session: the current family is kept and stamped, others revoked with reason `mfa_enrolled` (their access tokens die at once because the record is revoked; the old refresh token returns 401). From a forced-enrolment challenge: the new family is excluded from the revoke, so the current login is not killed (verified, and the old session is dead). Revoking others needs the password (session path) or the password-only challenge (forced path), so it is no new lever for an attacker.
- Concurrency (Postgres): enrolment racing a login or a refresh of an old family can leave one live family without proof (a login whose hook ran before the enrolment committed, or a refresh that checked before it). Its next refresh is refused, because MFA is then enabled, so the exposure is bounded by the 10-minute access-token life. Accepted.
- A refresh of a family that enrolment just revoked answers `token_reuse_detected` ("already used"): a misleading code and message but no event (nothing newly revoked). Info; return `token_invalid` or a revoked-specific code when the family was revoked for `mfa_enrolled`.
- Operational note for the settings task: switching `require_mfa_for_all` on makes every member's next refresh (within about 10 minutes) require re-login and enrolment, and that enrolment is password-only (F3). Turn-on needs a warning and, ideally, the admin-issued link.

### F12 (new). Lock-order inversion: a deadlock between MFA writes and refresh. Severity: Medium (availability of a security flow; fails closed). Required before first deploy.
Evidence on Postgres 16: enrolment confirm racing a refresh of an old family of the same user failed with `deadlock detected` in 1 of 12 runs; enrolment racing a refresh and a login failed in 5 of 12 runs (HTTP 500, nothing committed, so MFA was not half-enabled). Cause: `confirm_enrolment` (and `disable`, `regenerate_recovery_codes`, `begin_enrolment`) take the user row with `SELECT ... FOR UPDATE` (`mfa._lock_user`) and then, through `tokens.revoke_other_families` / `disable`'s stamp clearing, lock the token rows; `rotate_refresh` locks the family's token rows first and then inserts the new record, which takes `FOR KEY SHARE` on the same user row through the foreign key. Opposite orders, so a cycle. At `1739017` enrolment did not touch token rows, so this is new with the F2 fix; `disable` has the same inversion since the first commit.
Required fix (backend-dev): in `mfa._lock_user` use `select_for_update(no_key=True)` (`FOR NO KEY UPDATE` does not conflict with `FOR KEY SHARE`, so the foreign-key insert no longer waits for the user lock), keeping serialisation between MFA writers; add a Postgres race test for enrolment-versus-refresh and disable-versus-refresh (a loop of a dozen races, require no `OperationalError`). The same pattern exists in the S2-01 password reset and password change (`select_for_update` on the user, then `revoke_all_for_user`); apply the same change there. Do not retry in a loop to hide it.

### Sealed-secret binding (F6)
Payload `"<user_id>:<secret>"` is inside the Fernet token. Tried: user 1, 10, 11, 100 against each other (all refused), a secret containing `:` (round-trips, because only the first colon splits), payloads without a colon, `05:`, `+5:`, ` 5:`, `5 :` and an Arabic-Indic digit (all refused, the owner is compared as an exact ASCII decimal string), a non-numeric user id in `seal` (raises). A swap of two users' credentials makes each user's check raise `MfaCryptoError` (a loud 500 for those two users, no login, as intended). `reencrypt_all` and the command also refuse a swapped row.

### `rotate_mfa_keys` (F8)
Dry run is the default and writes nothing; `--apply` moves the rows and writes exactly one platform event with the count. Mixed key ids work. A row sealed under an unknown key id makes the whole command fail with `CommandError` and nothing at all is moved or audited (one transaction: all or nothing, verified). The message holds only the key id, never a key, secret or ciphertext (tested in the PR and again by me with keys of two generations). Second run reports 0 (idempotent). Known limits, Info: the dry run only opens rows that are not on the active key (rows already on it are not verified); reusing a key id for a different key value is not detected until a secret fails to open, loudly.

### Changed tests
`test_audit.py` and `test_auth_settings_and_i18n.py` now generate production keys with `Fernet.generate_key()` at run time: nothing weakened (the start-up failures still assert the reason under test, and a fresh key passes start-up, tested). `test_mfa_crypto_settings.py` only gained the `user_id` argument and kept every assertion. `test_mfa_hardening.py` is thorough (every refused key started with DEBUG off, tamper and swap cases, refusal leaves nothing revoked or rotated, header checks, command behaviour).

## Remaining items

Required before the first deploy with real approvers:
1. F12 (backend-dev, small).
2. Human decisions F3 (forced enrolment on the password alone: recommend the admin-issued one-time link) and F4 (replace authenticator and admin reset; the reset must not become a password-only re-enrolment).

Human-only, unchanged:
- Generate the production `MFA_ENCRYPTION_KEY` with the command in the PR (never a key from this repository or a typed value), different from `DJANGO_SECRET_KEY` and `JWT_SIGNING_KEY`, back it up, keep `DJANGO_DEBUG=0` on every Railway environment. Losing the key disables every authenticator.
- Decisions: F3, F4, decision 7 together with S2-01 F6, decision 10 (consider MFA for admins).
- Verify at deploy that the application database role has no UPDATE or DELETE on the audit tables.

Assigned to later tasks (unchanged): S5-03 (apply step-up to approve and reject, shorter or consumed window, hash binding and different-user rule), settings task (endpoint for `require_mfa_for_all`, with the warning above), S6-01 (SSO must run the post-password hook), notifications (emails for enrolment, recovery use, disable), dependency scan (lock file), frontend (trim code input, handle `step_up_required` and `mfa_required_relogin`).
