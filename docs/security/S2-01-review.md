# Security review: S2-01 email/password login (JWT)

- PR: #23, branch `task/S2-01-login`, head `09ad7ef`
- Reviewer: security agent (read-only), 2026-12-20
- Scope: 50 files, about 4,500 lines (accounts/, tenants/api.py, audit/payloads.py, settings, tests)
- Method: full read of the diff, then attacks run against a scratch worktree of the branch (SQLite, `DJANGO_DEBUG=1`, throwaway test files that were deleted afterwards; nothing was modified in the PR). The full backend suite passes in that worktree.
- Not run: PostgreSQL concurrency tests. The Docker daemon was not running on the review machine, so the parallel-refresh and parallel-login points below are judged by reading the SQL, not by execution.

## Verdict: BLOCKED (one required fix group, F1)

The design is sound and the hardest parts held up under attack: no algorithm confusion, no forged-token acceptance, no tenant or role taken from a token, rotation and reuse detection work, logout and password change cut off access tokens at once, enumeration responses are identical, the reset link is single use. One defect blocks the merge: a remote, unauthenticated request can make the JWT codec raise an unhandled exception (HTTP 500) with a malformed Bearer token (F1). The fix is small. Everything else is either a follow-up with an owner or a human decision. F2 is a deploy gate (not a merge blocker).

Re-review needed after F1 only. F2 to F6 may be fixed in the same pass or tracked, as listed in "Required before merge / before first deploy".

## What was checked and held

Each item below was attacked or verified, not only read.

| Area | Result |
|---|---|
| alg `none`, `None`, HS384/512, RS256, empty alg, even when correctly signed | refused (`algorithm`) |
| Header must be exactly `{alg, typ, kid}`; `jku`, `jwk`, `x5u`, `crit` extras; kid missing, unknown, list, dict | all 401 |
| Signature compared with `hmac.compare_digest`; payload parsed only after the signature passes | confirmed by code and by tampered-payload attempt (401) |
| Extra claim (`role`, `tenant`) in a validly signed token | 401 (`claims`) |
| Wrong `aud`, wrong `iss`, expired, bool as number, exp as string | 401 |
| Refresh token used as access token, and the reverse | 401 (`type`) |
| Token `sub` pointing at another user with a valid jti | 401 (record user must equal `sub`) |
| Unknown jti with a validly signed token | 401 (the record must exist and not be revoked) |
| Replay of a rotated refresh token | `token_reuse_detected`, whole family revoked, the newer refresh and access tokens die too |
| Logout | access token dead at once, refresh token dead |
| Password change | old access and old refresh dead, new pair works, `token_valid_after` set |
| Deactivated tenant or user | takes effect on the next request (`no_active_tenant`, 401) |
| Tenantless user | reaches exactly `me`, `logout`, `password-change`; all default-permission views 403 (test pins it) |
| Lockout | 5th failure returns 429 `account_locked`; correct password while locked is refused; same behaviour for unknown emails |
| Per-IP limit | 20 attempts then 429; `X-Forwarded-For` spoofing has no effect with hops 0; with hops 1 and a proxy that appends, the rightmost entry is used and spoofed left entries are ignored |
| Login enumeration | known, unknown and inactive: same status, body and header names; timings are the same class (one password hash each) |
| Reset request | 202 and an identical body and headers for known and unknown emails |
| Reset token | works once, second use is `invalid_reset_token`; link host comes from `FRONTEND_BASE_URL`, not the Host header; token is in the URL fragment |
| Refresh CSRF | missing header, header `0`, `Origin: null`, lookalike origin, subdomain origin, trailing-slash origin all 403; only a listed Origin passes; cookie is HttpOnly, SameSite=Strict, Path `/api/auth/token/`, Secure when not DEBUG, host-only |
| Option C | tenant context is set after DRF authentication from the DRF user only, restored in an ExitStack; context variable is per thread and per task; response is rendered inside the context |
| Audit payloads | allowlist is enforced in `record_platform_event` and in `emit`; failed login for an unknown email stores only `{"reason"}`; no email, IP, token or hash in any listed payload; `UNRESTRICTED_EVENT_TYPES` is empty in production and a test (AST) bans any production reference |
| Dependencies | none added (checked the file list: no requirements or lock changes). No licence issue |

## Findings

### F1. Malformed Bearer tokens cause unhandled exceptions (HTTP 500) before authentication. Severity: Medium. REQUIRED, blocks merge.

Files: `backend/accounts/jwt.py:121-127` (header parse) and `:135` (signing input encode); caller `backend/accounts/tokens.py:96-108` and `backend/accounts/authentication.py:271-284` only catch `TokenError`.

Reproduced against `GET /api/auth/me/` with no credentials:

1. A token whose first segment is base64url of `[[[[...` (about 3,000 bytes, so the whole token is under the 4 KiB cap): `json.loads(header)` raises `RecursionError`. Not caught. Response: 500.
2. A token whose first segment is a valid header with a known `kid` and whose second segment contains a non-ASCII character (for example `é`): `f"{head_b64}.{body_b64}".encode("ascii")` raises `UnicodeEncodeError` because the body segment is only validated after the signature. The `kid` is not secret (it is in the header of every token the attacker receives, default `k1`). Response: 500.

Impact: no authentication bypass (the request still fails), but it is an unauthenticated way to produce 500s and error-tracker noise, and it breaks the stated rule that a bad Bearer token is an explicit 401. It is also the kind of path where a later change could turn a 500 into something worse.

Also found, reachable only with the signing key (so Low, fix in the same pass): a signed payload with `exp = 10**400` raises `OverflowError` in `float(...)` (500); `NaN` and `Infinity` are accepted as `exp` (a non-expiring token); duplicate JSON keys are accepted with the last one winning (`jwt.py:139`, `json.loads` with no hooks).

Required fix:
- Validate all three segments with `_b64d` before building the signing input (reject non-ASCII early).
- Cap the header segment length (a real header is under 100 bytes; refuse above, for example, 256 characters) so `json.loads` cannot recurse on the header. Apply a similar guard to the payload (it is only parsed after a valid signature, but defence in depth).
- In `decode`, convert any `RecursionError`, `OverflowError`, `UnicodeError` or `ValueError` from parsing into `TokenError("malformed")`.
- Parse JSON with `parse_constant` that raises (reject `NaN` and `Infinity`) and an `object_pairs_hook` that rejects duplicate keys; check `math.isfinite` on `iat`, `exp`, `nbf`.
- Add tests for each of the inputs above and a small fuzz/property test: any string up to 4 KiB must return a `TokenError` or a `Claims`, never another exception type; `JWTAuthentication` must answer 401 for every one.

Owner: backend-dev.

### F2. `AUTH_TRUSTED_PROXY_COUNT` defaults to 0, which on Railway makes every per-IP limit global. Severity: High for production (deploy gate), Low for this merge.

Files: `backend/config/settings.py` (`AUTH_TRUSTED_PROXY_COUNT`), `backend/accounts/throttle.py:61-74`.

Behind a reverse proxy `REMOTE_ADDR` is the proxy, so all clients share one `login_ip` bucket (20 per 15 minutes) and one `refresh_ip` bucket (60 per 15 minutes). Consequences with the default: (a) anyone can lock every user out of login by sending 20 requests per 15 minutes; (b) with a 10-minute access lifetime, roughly 40 or more concurrently active users exhaust the shared refresh bucket and start getting `rate_limited` on refresh, which ends their sessions. The setting is silently wrong rather than loudly wrong.

The opposite error (hop count too high) lets a client choose its own bucket by sending `X-Forwarded-For`, which disables the per-IP limits (per-account lockout still holds).

Required fix before first deploy:
- When `DJANGO_DEBUG` is off, require `AUTH_TRUSTED_PROXY_COUNT` to be set explicitly (no default), so a missing value fails at startup (rule 3). A value of 0 stays legal when set on purpose.
- Document in the runbook how the human verified the hop count (infra to write, human to confirm: what Railway puts in `X-Forwarded-For`, whether it appends or replaces, and whether the service is reachable without the proxy).
- Consider also counting IPv6 clients by /64 (Low; an IPv6 attacker with a /64 gets 2^64 buckets).

Owner: backend-dev (startup guard), infra (runbook), human (value).

### F3. A lost refresh race, or a retry after a lost response, revokes the whole session. Severity: Medium (availability and usability, not a breach).

File: `backend/accounts/tokens.py:227-239`.

The conditional UPDATE is correct: only one of two parallel refreshes with the same token wins, and exactly one new pair is issued (no double issuance). The loser is treated as reuse and revokes the whole family, including the winner's brand new tokens. Legitimate causes: two browser tabs refreshing at the same moment, or a client retrying after a network failure where the first response was lost. The user is signed out.

Options (not chosen here, this is a design decision):
- A. Accept it and make the SPA refresh single-flight across tabs (Web Locks or BroadcastChannel) and never retry a refresh blindly. Task for S2-07 (frontend) after design approval.
- B. Server-side grace window of a few seconds in which presenting the immediately previous token is not treated as theft (it returns a clear `refresh_in_progress` error without revoking, or returns the same successor). More code, more attack surface.
Recommendation: A for the MVP, and write the rule into the S2-07 task.

### F4. Failed logins for unknown emails write one immutable platform event each. Severity: Medium (storage growth in a table nobody can prune).

File: `backend/accounts/views.py:203-214` (`_record_failure`), `backend/accounts/audit_events.py`.

Each failed attempt for any email string, including random unknown ones, adds a row to the platform audit log, which the application role cannot delete and backups retain. With a correctly configured proxy the per-IP limit caps one source at 20 attempts per 15 minutes (about 1,900 rows per day), but a distributed attacker or a mis-set hop count (F2) makes it unbounded. Known accounts are capped at about 6 events per lock window. There is no secret or PII in the rows, so this is a growth and noise problem, not a leak.

Required fix before first deploy (not a merge blocker): do not write an event for each failed attempt against an unknown or inactive email. Write the event for known accounts (already capped by lockout) and, for unknown emails, one aggregated event per throttle window per IP bucket (for example only when the per-IP counter first crosses a threshold), with the counts living in `AuthThrottle`. Add a test that 1,000 unknown-email attempts write a bounded number of events.

### F5. Reset email is sent inside the request for existing accounts only (timing enumeration). Severity: Medium for production, not a merge blocker.

File: `backend/accounts/views.py:402-413`.

The builder lists this. Judgement: real. SMTP latency (tens to thousands of milliseconds) is added only for existing, active accounts, while a hash costs about the same for everyone on login. It is rate limited (3 per hour per account, 10 per hour per IP, both before and regardless of existence), so enumeration is slow but possible, and it grows worse once F2 is fixed per IP. Fix: queue the email on Celery (already in the stack) and do the same amount of synchronous work for known and unknown emails (event write plus enqueue, or a dummy enqueue). Needs infra consulted (worker, email provider variables) and a human choice of provider. Track as a follow-up task due before the first deployment; the owner decided no signup flow exists, so accounts are operator-created and the exposure is the list of customer staff emails.

### F6. Lockout can be used to deny service to a named account. Severity: Medium (design trade-off, human decision).

Files: `backend/accounts/throttle.py`, `backend/accounts/views.py:171-192`, `config/settings.py` (`AUTH_THROTTLES`).

The builder flags it. Confirmed: anyone who knows an email can send 5 bad passwords every 15 minutes and keep that account locked, and the correct password is refused while locked. It needs only 5 requests per window per target, within the per-IP limit of 20, so one IP can pin about four accounts. Also: a successful login resets the failure counter, so an attacker gets a fresh 4 guesses after each legitimate login (minor); password reset completion does not clear the lock, so a locked-out user who resets their password is still locked until the 15 minutes pass.

Options for the human (do not choose here):
1. Keep as is (simple, brute-force safe, DoS possible). Acceptable for an MVP whose users are few and known.
2. Lock per (account, IP) instead of per account, plus a higher account-wide ceiling (for example 30 failures per hour) that only adds delay. An attacker locks only their own IP; a distributed guess is still slowed.
3. Progressive back-off (1 s, 2 s, 4 s ...) instead of a hard lock.
My recommendation: option 2, together with F2 being correct (it relies on a trustworthy client IP). Whatever is chosen: completing a password reset should call `throttle.clear("login_account", email)` (small, safe, in the next change).

### F7. Startup checks accept weak key material and unsafe URLs. Severity: Low. Fix in the same pass as F1 if convenient.

File: `backend/config/settings.py` (JWT block).

Verified by running settings with `DJANGO_DEBUG` off:
- A 40-character key made of 10 distinct letters repeated (`abcdefghij` x4) passes the entropy check (`len(set(key)) < 10`).
- `JWT_PREVIOUS_SIGNING_KEYS=k0:a` is accepted. Previous keys are verification keys, so a 1-character previous key lets anyone sign tokens under kid `k0`. (The attacker would still need a live jti from the database, which limits damage, but it should not be possible.) Apply the same length and entropy checks to every previous key.
- A previous-keys entry without a colon raises a bare `ValueError` (loud, acceptable, but give it a clear message).
- `AUTH_ALLOWED_ORIGINS` may be empty in production. That is safe (every browser refresh is refused with 403) but silent; fail startup when it is empty and `DJANGO_DEBUG` is off.
- `FRONTEND_BASE_URL` may be `http://` in production; require `https://` so reset links are not sent in clear.
- With `DJANGO_DEBUG=1` the signing key defaults to a value published in the repo and the cookie loses `Secure`. DEBUG mis-set in production is the same exposure the repo already has for `SECRET_KEY`. Mitigation worth stating: a forged access token also needs a valid jti that exists in the database and belongs to the claimed user, so the published key alone does not authenticate anyone. Recommendation (human decision whether to add): a startup refusal when DEBUG is on and `DATABASE_URL` points at a non-local host.

### F8. Logout can be missed by a concurrent refresh. Severity: Low.

File: `backend/accounts/tokens.py:180-183, 227-240`.

If logout's `revoke_family` runs while a refresh transaction for the same family is open, the UPDATE blocks on the old row, then only re-evaluates that row; the new record inserted by the refresh is not in its snapshot and stays unrevoked. The window is milliseconds and needs the user's own tokens. Fix: in `rotate_refresh`, after issuing, re-check inside the same transaction that no record of the family is revoked (or lock the family rows with `select_for_update` in both paths).

### F9. Logout requires a valid, unexpired access token. Severity: Low.

File: `backend/accounts/views.py:277-296`.

After the 10-minute access token expires the user cannot log out through the API; the refresh cookie stays valid up to 8 hours (7 days chain cap). The SPA can refresh and then log out, but a client that simply calls logout gets 401 and may leave the cookie in place. Suggest also accepting the refresh cookie (with the same header and Origin checks as refresh) for logout, or document that the client must refresh first. Frontend note for S2-07.

### F10. Auth views accept form-encoded and multipart bodies; login has no Origin check. Severity: Low.

Files: `backend/config/settings.py` (`REST_FRAMEWORK`, no `DEFAULT_PARSER_CLASSES`), `backend/accounts/views.py`.

DRF's default parsers allow a cross-site HTML form to POST to `/api/auth/login/` without a CORS preflight. Browsers refuse to store a SameSite=Strict cookie from a cross-site response, so the cross-site login (session fixation of an attacker's account) does not work today, but that is one layer. Cheap defence in depth: set `DEFAULT_PARSER_CLASSES` to JSON only, and apply the Origin check used for refresh to login and reset requests when an Origin header is present.

### F11. Password reset confirmation is not serialised. Severity: Low.

File: `backend/accounts/views.py:422-448`.

Two parallel confirmations with the same valid token can both pass `check_token` before either changes the password; the second then overwrites the first password. Needs a valid token (so the attacker already controls the mailbox). Fix: inside the atomic block, lock the user row with `select_for_update()` and run `check_token` after the lock.

### F12. Smaller observations. Severity: Info or Low, no action required unless stated.

1. Non-canonical base64url signatures (unused trailing bits changed) are accepted: a different token string with the same meaning. No impact because revocation is by jti, not by token string. (`jwt.py:_b64d`.)
2. The old access token of a rotated refresh stays valid until its own expiry (at most 10 minutes) unless the family is revoked. This is the documented design and matches the "up to 10 minutes" the builder describes for the stateless alternative; acceptable.
3. `clean_email_address` trims whitespace and newlines (documented as normalisation) but its docstring says it never repairs; wording only. NFKC maps full-width letters, `ﬁ` and the Kelvin sign to ASCII; because stored and looked-up values go through the same function there is no cross-account collision. `validate_email` still accepts quoted local parts and domain literals such as `a@[127.0.0.1]`; only the operator creates users, so no action. The migration does not normalise rows that already exist; there are no production users yet.
4. No `__Secure-` prefix on the refresh cookie name. A same-site attacker (a hijacked subdomain) could plant their own refresh token in a victim's browser. Low; relevant once the custom domain is chosen (owner decision 1 in the PR on cookie versus body delivery).
5. The `me` response has no `Cache-Control: no-store`; token responses do. Add it for consistency.
6. `create_user` is sound: password via `getpass` twice or `--password-stdin`, never argv or environment; validators applied; duplicate handled through the unique constraint inside a savepoint; the event payload is `{user_id}` only; nothing secret is printed. Its messages are English only, and the `user.created` event has no operator identity (`actor=None`). Both are acceptable for an operator CLI; the human should confirm that CLI text is out of rule 7 scope.
7. Streaming responses are iterated after `dispatch` returns, so a streaming view that queries tenant data would hit `TenantContextMissing` (loud, not a leak). None exist.
8. The route-enumeration test pins `permission_classes` at class level; a view overriding `get_permissions` would not be seen. Add this to the harness when the first such view appears.
9. Migration `0007` is additive only; the table definitions match the models (`makemigrations --check` clean per the PR).

## Answers to the specific questions

**Hand-written codec versus PyJWT.** Opinion: the codec is acceptable in design (single algorithm, exact header, exact claim set, signature before payload, constant-time compare, key id lookup by dictionary) but it failed the first test I gave it (F1), which shows the cost of owning parsing code. PyJWT (MIT) with `algorithms=["HS256"]`, `options={"require": [...]}` and `leeway` would have turned every F1 input into a `DecodeError`. It does not enforce an exact header or exact claim set, so the strict wrapper and the single seam in `accounts/jwt.py` would stay. Reasons to prefer the library: fewer parsing bugs to own, a maintained CVE feed (pip-audit), and S6-01 (Google and Microsoft SSO) will bring a JWT/OIDC library into the dependency tree anyway, so keeping one code path for tokens is simpler to audit. Reasons to keep it: zero dependency, about 100 lines, and the tests in `tests/test_jwt.py` are strong. My recommendation: either is acceptable once F1 is fixed with the fuzz test; if the owner has no strong preference, switch to PyJWT behind the same seam when S6-01 lands. This is the human's call (licence is not an issue either way: MIT).

**Does DEBUG on in production bypass the key checks?** Yes: with `DJANGO_DEBUG=1` the key checks are skipped and the published dev key is used; the cookie is not Secure. The exact string `1` is required (`true`, `True`, `yes` keep production mode and so fail startup without a key, which is the safe direction). Forged tokens still need a live jti (see F7).

**Key rotation.** Works as designed: unknown kid is refused, previous keys verify only, a previous key equal to the active key or id is refused at startup. Gap: previous keys are not strength-checked (F7). No runbook for rotation yet (infra).

**Tenant context stale or leaked.** Not reproducible. The context is a `ContextVar`, set only from the DRF-authenticated user, reset in an ExitStack on every exit path, and the existing tests (exception in view, bad token, permission denial, later step raising, lazy rendering) pass. A view with `IsAuthenticated` and no mixin is the one pinned gap; the enumeration test forbids it in the real URL conf.

**Refresh rotation not audited.** Judgement: acceptable for the MVP. A rotation every 10 minutes per user would be the largest source of immutable rows. Reuse, logout, login, lock and password events are audited, which are the security-relevant ones.

**Reuse event written once per incident.** Acceptable and correct (`newly_revoked` gate).

## Tests changed by the PR (none weakened)

- `tests/test_auth_hardening.py`: the bare-view pin was strengthened from "accepts a 500" to "clean 403 and the view never runs", with the old assertion kept as the pinned explicit-`IsAuthenticated` gap. Verified.
- `tests/harness/world.py`: `client_for` now uses real bearer tokens, so every harness scenario runs under token authentication (gate G2 of S1-06 met). Session behaviour kept as `session_client_for`.
- `tests/test_audit.py`: the subprocess tests now pass production keys; without that they would pass for the wrong reason. Verified that the audit variable assertions are unchanged.
- `tests/test_platform_audit.py`, `tests/test_db_reset.py`: patch `UNRESTRICTED_EVENT_TYPES` inside the tests only. In production it is `frozenset()`, a test asserts that, and an AST test bans any other production reference. Note the throwaway set includes the real type `user.created`, so those mechanics tests do not exercise the allowlist for it; `tests/test_payload_allowlist.py` and `tests/test_create_user.py` do.
- Gap noted for the S2-03 era: the AST ban is a tripwire (a string-built attribute name would evade it); behavioural tests carry the proof, which is the project convention.

## Follow-ups from earlier reviews

- S1-07 F5 (tenantless allowlist): done, exact URL names pinned to view classes, JWT enforced by explicit `IsAuthenticated` on three views plus a pinning test.
- S1-07 email shape and one normalisation: done (`accounts/emails.py`), see F12.3.
- S1-07 F6 (ban `IsAdminUser`, `DjangoModelPermissions`, `has_perm`): was assigned to S1-06 and is untouched here.
- S1-06 G2 (per-endpoint scenarios under token auth): met. S1-06 G1 (differential header-leak check) is still due before S2-03 registers the first list endpoint; unchanged by this PR.
- S2-17 hard gate (per-event-type payload allowlist before the first caller of the platform log): met, with F4 as an additional rate concern.
- S2-13 and S2-18 harness gates for token auth: met by the same change. Password validators: applied on change, reset and `create_user`. They are Django's four defaults (minimum length 8); raising the minimum is a human policy choice, not a finding.

## Required before merge / before first deploy

| ID | Item | Owner | When |
|---|---|---|---|
| F1 | Codec never raises anything but `TokenError`; strict JSON (no NaN, no duplicate keys); fuzz test | backend-dev | Before merge (blocks) |
| F7 | Strength checks on previous keys; https and non-empty origins in production | backend-dev | Preferably in the F1 pass; otherwise before deploy |
| F2 | Require `AUTH_TRUSTED_PROXY_COUNT` explicitly in production; runbook for the hop count | backend-dev, infra | Before first deploy |
| F4 | Bound audit writes for unknown-email failures | backend-dev | Before first deploy |
| F5 | Send the reset email from a Celery task | backend-dev, infra | Before first deploy |
| F6 | Clear the login throttle after a completed reset (now); lockout policy | backend-dev, human | Clear now; policy before first deploy |
| F3, F8, F9, F10, F11 | As described | backend-dev, frontend-dev (F3 option A, F9) | Next sprint, one task |

## Human-only items

1. Production variables (the human creates and sets them; none are in the repo, only names): `JWT_SIGNING_KEY` (random, at least 32 characters, never the same as `DJANGO_SECRET_KEY`), `JWT_SIGNING_KEY_ID`, `JWT_PREVIOUS_SIGNING_KEYS` when rotating, `FRONTEND_BASE_URL` (https), `AUTH_ALLOWED_ORIGINS`, `AUTH_TRUSTED_PROXY_COUNT`, and the email variables. `DJANGO_DEBUG` must not be set to `1` in production.
2. `AUTH_TRUSTED_PROXY_COUNT` value, after confirming how Railway builds `X-Forwarded-For` (F2).
3. Email provider choice (F5); until chosen, production reset emails cannot be sent and the default from address `no-reply@localhost` is not deliverable.
4. Lockout policy (F6): keep, per account and IP, or progressive back-off. Also the lifetimes and limits in the PR (access 10 minutes, refresh 8 hours, chain cap 7 days, 5 failures, 15-minute lock) are proposals; I found nothing unsafe in them.
5. Refresh token delivery: the cookie design needs the SPA and API under one registrable domain (as the PR states). Reject the body option for security reasons unless the domain cannot be shared; if chosen, an XSS-readable refresh token is a downgrade and needs a new review.
6. Library or hand-written codec (see the opinion above).
7. Refresh-race behaviour (F3 option A or B).
8. Whether CLI text is exempt from the bilingual rule (F12.6).

## Items assigned to later tasks

- S2-02 (MFA): the hook `AUTH_POST_PASSWORD_HOOKS` runs after the password check and before tokens are issued, which is the right place. A failed second factor counts as a login attempt in `attempt()` but never calls `register_failure`, so lockout works through the count only; S2-02 must test that a correct password plus wrong codes locks the account, and that password change requires a fresh MFA once MFA exists.
- S2-07 (frontend shell): single-flight refresh across tabs (F3), logout after expiry (F9), keep the access token in memory only, send `X-Auth-Refresh: 1` on refresh, and a missing-key test for the new error codes.
- S6-01 (SSO): decide the library question first; SSO users must still pass the post-password hook.
- Infra: rotation runbook, `.mo` rebuild step (msgfmt is not on the build machines; the staleness test guards it), email variables, a worker for F5.

## Status of the PR

BLOCKED until F1 is fixed and re-reviewed. After the fix, security can approve; the human then merges (Security-critical PR, line-by-line human review).

---

# Re-review of 1c04151 (fixes for F1, F2, F7, F8, F10, F11)

- Reviewed: `09ad7ef..1c04151` plus the whole branch where it matters, 2026-12-20.
- Method: scratch worktree of `origin/task/S2-01-login`, SQLite, `DJANGO_DEBUG=1`. PyJWT 2.15.1 was installed into a separate scratch directory (not into the project venv) to run the branch. Full suite on the branch: 1042 passed, 14 skipped. The throwaway attack test was deleted afterwards. Docker was not started (the daemon was not running), so the two-thread Postgres race tests were not executed by me; I read them and the locking code, and rely on the PR's report of a green Postgres run (1051 passed).

## Verdict: APPROVED

F1 is fixed and the move to PyJWT did not weaken any strict check. No new blocking finding. The items under "Required before first deploy" and "Human-only" remain open and are not merge blockers.

## F1: re-ran the attacks against `GET /api/auth/me/`

All of these now return 401, never 500 (control with a real token returns 200):

- nested brackets header (3,000 bytes), non-ASCII body segment with the known kid, token over 4 KB, 4,000-character body segment, bad padding, one-character signature;
- signed payloads with `exp = 10**400`, `NaN`, `Infinity`, `-Infinity`, a float `exp`, `exp = 2**41` (over the bound), negative `iat`, duplicate `sub` keys, an extra `role` claim;
- alg `none`, `None`, `hs256`, HS384, HS512, RS256, an unsigned `none` token with empty signature;
- headers with `jwk`, `jku`, `crit` plus `b64:false`; unknown kid; wrong key; tampered payload with the old signature; expired; wrong `aud`, wrong `iss`, `type=refresh` presented as access; a real refresh token presented as access;
- a 400-case random mutation fuzz of valid and near-valid tokens: zero responses of 500 or above.

## PyJWT migration: no strict check was lost

Read `accounts/jwt.py` in full. Findings:

- Algorithm pinning: the list given to PyJWT is the constant `["HS256"]` and the header `alg` is compared to `HS256` before PyJWT is called. PyJWT's own `crit` handling, `jwk` and `jku` handling is never reached because the header must be exactly `{alg, typ, kid}` first (tested above).
- Signature before trust: the header is parsed (strict, 256-character cap) only to pick the key; `PyJWS.decode` verifies the HMAC (constant time inside PyJWT) and returns raw payload bytes; the payload is parsed only afterwards. The high-level `jwt.decode`/`decode_complete` convenience paths, which have their own claim handling, and any `verify_signature=False` or `get_unverified_header` path are not used (grep confirms only `PyJWS(...).encode/decode` and exception classes).
- Strictness that PyJWT does not provide is kept in the wrapper: exact claim set, strings for string claims, integer-only bounded times (0 to 2^40), exact `iss`, `aud` and `type`, injected clock with leeway, duplicate-key and NaN/Infinity refusal, size caps on whole token, header and payload.
- Every exception type from parsing is mapped to `TokenError("malformed")`. A misconfigured key that PyJWT refuses (for example a PEM-looking secret) also lands there (401), which is loud and safe.
- Key rotation: unchanged (kid dictionary; previous keys verify only; encode uses the active key). Access versus refresh confusion: unchanged (`type` compared exactly; refresh token as access returned 401 above).
- Non-canonical base64 signature (F12.1): PyJWT is the signature verifier now; no security impact either way because revocation is by jti.
- Pin and licence: `PyJWT>=2.8,<3` in `backend/pyproject.toml`; the version installed here was 2.15.1; licence MIT (`License-Expression: MIT`); pure Python with no required dependencies on Python 3.12 (the `cryptography` extra is not requested). CI and the Dockerfile install from `pyproject.toml` (`pip install -e "backend[dev]"`, `pip install ".[dev]"`), so the dependency is installed in both. There is no lock file, so the exact version is not pinned; consider adding a lock or an upper-bound minor pin when the project adopts one (Low, infra/backend, recorded for the dependency scan task).

## Other fixes

| Finding | Result |
|---|---|
| F2 | `AUTH_TRUSTED_PROXY_COUNT` missing with DEBUG off stops startup; a negative or non-numeric value stops startup; 0 legal when set. Verified by running settings. Still needs the human value and a runbook (below). |
| F7 | `abcdefghij` x4 refused; weak or malformed previous keys refused with a clear message; empty `AUTH_ALLOWED_ORIGINS` and non-https `FRONTEND_BASE_URL` refused. Verified by running settings. Remaining nit (Info): origin entries are not validated for shape (a stray `null` or wildcard text would be taken literally as an allowed origin string; `*` has no wildcard meaning, `null` would allow sandboxed-iframe origins). Reject entries that are not `https://host[:port]` when DEBUG is off, in a later pass. |
| F8 | `_lock_rows` takes a row lock in a separate statement before the update in `revoke_family`, `revoke_all_for_user` and `rotate_refresh`, so a concurrent insert is seen. The reasoning is correct for PostgreSQL (and a no-op on SQLite, where writers are serialised). Not executed by me (no Docker); the two-thread test exists in `tests/test_auth_races.py` and the PR reports it green on Postgres. |
| F10 | JSON-only parsers; Origin check on login, reset request and reset confirm; `me` has `Cache-Control: no-store`. Judgement on a request with no Origin being allowed: acceptable. A browser always sends Origin on cross-origin and same-origin POSTs, so only non-browser clients omit it; those carry no ambient cookie authority on these endpoints, login sets no cookie that a foreign page could exploit (SameSite=Strict), and the refresh endpoint also requires the custom header. The stricter option (refuse a missing Origin) would break curl, server-to-server and any future mobile client; it stays a human option, I do not require it. |
| F11 | Reset confirm locks the user row and re-checks the token inside the transaction; Postgres race test exists. |
| F6 (small part) | Completing a reset clears the login lock; confirmed in the diff and by a test in `test_auth_api.py`. |

### Integer-second `iat`, `exp` and `token_valid_after`

Judged: no exploitable gap. Both sides are floored to whole seconds and compared with `<`, so a token issued after the password change in the same second still passes (correct), and a token issued BEFORE the change in the same second is not rejected by the cut-off. That older token is still rejected because `invalidate_all_tokens` revokes every record of the user in the same transaction, and every access and refresh check requires a live record; the cut-off is the second control and now has one-second granularity. A token minted by a request that races a password change inside the same second and commits after the revoke could escape the revoke, but F8's row lock closes that on Postgres and the user must hold a valid session. The test that proves the cut-off alone now sets the cut-off two seconds ahead (needed for the granularity; it still proves the control works, not weakened). Info only.

### Tests

Compared the test diffs in the PR: removed lines are the old float clock (`NOW = 1_800_000_000.0` to an integer), the cut-off test (now `+2 s`, see above), the two previous-key examples that the new strength check correctly rejects (replaced with strong keys), and one claim-type parametrisation that was widened, not narrowed. `tests/test_audit.py` only gained the two new required production variables (otherwise startup would stop for that reason and the audit assertions would pass vacuously). No assertion was weakened; the new tests (fuzz, F1 reproducers, races, settings) add coverage.

## Required before first deploy (not merge blockers)

1. F2: the human sets `AUTH_TRUSTED_PROXY_COUNT` after confirming how Railway builds `X-Forwarded-For` (appends or replaces; whether the service is reachable without the proxy); infra writes the runbook line.
2. F4: bound audit writes for failed logins for unknown emails (deferred by decision; unbounded immutable growth under a distributed attack or a wrong hop count).
3. F5: send the reset email from a Celery task so known and unknown emails take the same synchronous work (deferred by decision; needs the email provider).
4. F6 policy: lockout policy decision (keep, per account and IP, or progressive back-off). Account-lock denial of service remains until chosen.
5. F3 (frontend single-flight refresh) and F9 (logout after access expiry) are to be written into S2-07; F3 is not a deploy blocker but a multi-tab user will be signed out until it exists.

## Human-only items (unchanged)

Production variables (names only in the repo): `JWT_SIGNING_KEY` (random, 32 or more characters, not repeating, different from `DJANGO_SECRET_KEY`), `JWT_SIGNING_KEY_ID`, `JWT_PREVIOUS_SIGNING_KEYS` during rotation, `FRONTEND_BASE_URL` (https), `AUTH_ALLOWED_ORIGINS` (exact origins), `AUTH_TRUSTED_PROXY_COUNT`, the email variables; `DJANGO_DEBUG` must not be 1 in production. Email provider; lockout policy; refresh-delivery choice (cookie needs SPA and API under one registrable domain); stricter missing-Origin rule (optional); whether CLI text is exempt from the bilingual rule; merge of this Security-critical PR after line-by-line human review.

## Later tasks

S2-02: correct password plus wrong second factor must lock the account, and password change must require a fresh MFA. S2-07: single-flight refresh, logout after expiry, access token in memory only. S6-01: SSO accounts still pass the post-password hook; reuse PyJWT behind the same seam for provider tokens only with a separate key-handling review (RS256 and JWKS are a different trust model from this HS256 wrapper and must not share its pinned algorithm list). Dependency scan task: add a lock file so PyJWT's exact version is recorded.
