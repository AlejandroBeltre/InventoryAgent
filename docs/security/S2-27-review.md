# Security review: S2-27 (PR #36): lockout per account and IP, failed-login aggregation, reset email via Celery

- Task: S2-27 (Security-critical), FR-A3. Follows S2-01 review findings F2, F4, F5 and F6.
- Branch: `task/S2-27-lockout-policy`, head `45494cb`.
- Reviewed: the full diff against `main`, the PR body, `accounts/throttle.py`, `accounts/locking.py`, `accounts/audit_events.py`, `config/celery.py`, `.github/scripts/db-grants.sql`, and the new and edited tests.
- Owner decision, 2026-12-23: "Bloquear por cuenta mas IPs". This answered the S2-01 F6 recommendation to lock per account and IP, with a higher account-wide ceiling.
- Method: I read the code. I did not run the test suite. I ran one stdlib `ipaddress` check to confirm how zone ids and odd forms are parsed. It does not touch the repository.

## Verdict: BLOCKED (one required fix, F1)

The lockout design matches the owner's decision and holds up against the attacks I tried: IP rotation, IPv4-mapped addresses, zone ids, spoofed `X-Forwarded-For`, interleaving successes, and races. The Celery reset email is correct. The aggregation is correct for the rows it covers.

One requirement of S2-01 F4 is still not met. Lock events for unknown emails are still written to the immutable platform log once per lock, outside the aggregation. An attacker can therefore still grow that log at about one row for every five attempts, without limit (F1). S2-27 is the task that closes F4 before first deploy, so this blocks. The other findings are Low or Info and do not block.

## What was checked and held

Lockout (claim 1):
- Pair: 5 failures of one account from one network lock that account for that network for 900 s. The ceiling (20) locks the account everywhere for 900 s. Both counters are taken before the secret is checked, with F() increments (`throttle.attempt`). The PostgreSQL race tests show parallel guesses stop at the limit and produce exactly one lock event.
- A locked or full pair returns before the ceiling is touched (`lockout.py:78-81`). When the ceiling refuses, the pair slot is refunded (`lockout.py:83-84`). Pinned by `test_a_locked_pair_cannot_push_the_ceiling`.
- Slot give-back: `factor_ok` refunds only the ceiling slot that this request took. It is bound to that slot's `window_started_at` and never goes below 0 (`throttle.py:205-216`). Net effect: the ceiling counts failures plus attempts still in flight. A success never clears failures made from other networks. A completed login clears only its own pair (`succeeded`). All keys contain the normalised email (stored emails carry a `Lower()` check constraint, so `user.email` in the MFA and reset paths is the same string). An attacker who logs into its own account cannot affect another account's counters. An attacker who knows one valid password for the victim gains nothing it did not already have.
- Wrong MFA codes (verify, enrolment confirm, step-up) go through the same `begin` and `fail`, on the request's network. A correct password for an MFA account uses one pair slot. That slot is freed only when MFA completes (see F6).
- A completed reset calls `clear_account`. It clears the ceiling by key and every pair through the new `subject_hash` (an HMAC with its own salt). `test_clear_account_touches_only_that_account` pins that it touches only that account.
- Client IP: `throttle.client_ip` (trusted hop count) is unchanged. `network_bucket` only normalises its output. IPv4 counts per address. IPv6 counts per /64. IPv4-mapped addresses (`::ffff:a.b.c.d`) count as their IPv4 address. Zone ids are dropped by `IPv6Network(...)`: `fe80::1%eth0` and `fe80::1%1` both map to `fe80::/64`, so changing the zone id does not create new buckets. Values that do not parse become `raw:<value>` (see F2). Missing `REMOTE_ADDR` becomes the shared key `raw:unknown`, which fails closed. Spoof tests cover 0 and 1 hops.
- Other per-IP limits (`login_ip`, `refresh_ip`, `reset_ip`, `confirm_ip`, `mfa_ip`) all now use `client_bucket`. None got weaker against an attacker. IPv4 is unchanged. IPv6 goes from /128 to /64, which is stricter. A mapped address now merges with its IPv4 form. Grep shows no remaining raw `client_ip` key except the login view's `address`, which feeds `network_bucket` and `ip_prefix`.
- Enumeration: the keys do not depend on whether the account exists. Known and unknown emails do the same database work on the failure path: one user lookup, `fail`, `emit_locks`, `record`. `test_unknown_and_known_emails_behave_identically_through_both_locks` compares status, body and `Retry-After` through both locks. The codes `account_locked` and `rate_limited` and the `Retry-After` behaviour are unchanged.
- Settings guard: `0 < pair < ceiling`, both lockouts positive, `0 < AUTH_IPV6_PREFIX <= 128`. Present (`settings.py:189-198`). See F3 for the two new settings it does not check.

Aggregation (claim 2):
- `LoginFailureWindow` is keyed by (user id or 0, reason, prefix, fixed window). `reason` comes from a fixed set of two values, so an attacker cannot vary it. The only attacker-controlled dimension is the number of distinct /24 or /48 networks. That is the intended bound.
- `ip_prefix` is built server-side: /24 for IPv4, /48 for IPv6, mapped addresses become IPv4, and anything else becomes the fixed word `unknown`. No full address and nothing about an unknown email is stored.
- `flush` is idempotent. `SELECT ... FOR UPDATE SKIP LOCKED`, the event inserts and the delete all happen in one transaction, so two sweeps never summarise the same row twice. A failure that hits a row deleted by a sweep is counted again on a new row. `FailureNotCounted` fails loudly. The race test checks that the total is exactly 120.
- Lock order: the counter rows are rank 3. Users are read without locks. Audit inserts take FOR KEY SHARE on the user and tenant rows, which is compatible with the FOR NO KEY UPDATE that `lock_user` takes. No cycle with `accounts/locking.py`. The `ALLOWED_ROW_LOCKS` entry is justified.
- A successful login after many failures is still visible at once (`auth.login_succeeded` and the lock events are not aggregated). The failure summary follows at the end of the window, with first and last times.

Reset email (claim 3):
- The view does the same work for known, unknown and inactive emails: one platform event in its own transaction, then one `delay`. The task gets only `user_id` or `None`. The reset token is created in the worker, so it never reaches the broker, the result backend or the task arguments. The result backend stores only a status string or `ResetEmailFailed('<ClassName>')`.
- `raise ... from None` sets `__suppress_context__`. The tracebacks that Celery and the standard `traceback` module format therefore leave out the SMTP exception. A test checks both the log and `result.traceback`.
- `CELERY_TASK_ALWAYS_EAGER = False` is set in `settings.py`. Eager mode is on only in `settings_test.py`, with `EAGER_PROPAGATES = False`. `config/celery.py` uses `namespace="CELERY"` and `autodiscover_tasks()`, so a real worker registers `accounts.send_password_reset_email`.

Migration `0009`: an AddField with a constant default (metadata-only on PostgreSQL 11 and later), two indexes, one new table and one constraint. All of it is reversible and nothing is lost. Existing `login_account` rows keep the same key hash and simply get the new limit of 20. Their `subject_hash` is empty, which is harmless because the ceiling is cleared by key. The table name has no "audit" in it, so `db-grants.sql` gives it full DML, which it needs.

Edited tests: none weakened.
- `test_auth_api.py`: the per-account test was renamed and extended. It now also asserts that another address can still sign in. The audit tests close the window before they assert. The throttle row count went from 2 to 3. The email failure test now patches the task.
- `test_auth_commit.py`: still runs in real autocommit. It now also asserts the pair, ceiling and window rows, and the flushed event.
- `test_lock_order.py`: adds one entry with a reason.
- `test_payload_allowlist.py`: every refusal test still refuses. The missing-key test now starts from `{"reason"}`.

The guard change in `test_no_listed_key_looks_like_a_secret_or_personal_data` (from "no key contains `ip`" to "exactly one key contains `ip`, and it is `ip_prefix`") is acceptable. The key set is still pinned exactly, the other forbidden words still apply, and a separate test pins the truncation. Two caveats:
- The test comment says the owner asked for the prefix. I can find no such decision in the SOW, the backlog or the PR, and the PR lists it as open option 4. Owner decision O3 below.
- Nothing enforces the value's shape at write time (F4).

## Findings

### F1. Lock events for unknown emails are not aggregated, so the platform log still grows with attempts. Severity: Medium. REQUIRED, blocks merge.

Files: `backend/accounts/views.py:200-222` (`LoginView`), `views.py:135-155` (`emit_locks`), `backend/tests/test_lockout_policy.py:282` (`test_platform_unknown_lock_events_carry_no_identity` pins one event per five failures).

Each pair lock writes `auth.account_locked` immediately. For an email with no account, it goes to the platform log with `user=None`. An attacker picks a new random email every 5 attempts. From one IPv4 address (`login_ip` allows 20 per 15 minutes) that is 4 immutable rows per address per window. With K addresses it is about 4K rows per window (about 400K rows per day for a 1,000-address botnet), plus one ceiling event for every 20 failures on any email that is spread over 4 networks. Before this PR it was 20K rows. The improvement is 5 times, not a bound. These rows carry no information an investigator can use: there is no account, and the network is deliberately not recorded. The F4 requirement was that unknown-email attempts write a bounded number of events. The new API test (`test_unknown_emails_through_the_api_are_bounded_and_identity_free`) does not catch this because it uses 40 different emails with one attempt each, so no lock is ever reached.

Required fix (backend-dev):
- Stop writing an immediate `auth.account_locked` for user `None`. Count those locks in the per-window aggregation instead, for example as a `LoginFailureWindow` row with `user_id=0` and a lock reason, summarised like the failures.
- Keep the work the same for known and unknown emails. Both paths still make one write. Only the destination differs, and that is not visible in the response.
- Known accounts can keep immediate lock events. They are bounded by the number of users: about 4 pair locks plus 1 ceiling lock per account per lockout cycle.
- Add an API-level test: N unknown emails × 5 failures each, from M addresses in one /24, write at most a constant number of audit rows per window. A literal implementation is "≤ 1 row per (reason, /24, window)". Keep `test_platform_unknown_lock_events_carry_no_identity`, rewritten for the new shape. Do not delete it.
- Update the `reason` vocabulary comment in `audit/payloads.py` if a new reason is added.

### F2. Unparsable client addresses silently become per-string buckets. Severity: Low.

File: `backend/accounts/throttle.py:100-103`.

`raw:<value>` is used as a separate bucket for every distinct string. This is only reachable when the trusted hop entry is not a bare IP, for example a proxy that appends a port (`1.2.3.4:5678`, which I checked does not parse) or brackets. If Railway did that, every connection would get a fresh pair and `login_ip` bucket. The pair lock and all per-IP limits would be silently disabled. The ceiling would still hold. Rule 3 asks for this to fail loudly.

Recommended fix (not required for merge): log a warning (no address in the message) or count a metric when a `raw:` bucket is produced while `AUTH_TRUSTED_PROXY_COUNT > 0`. Infra item I3 confirms the header format.

### F3. Two new settings are not validated at startup. Severity: Low.

File: `backend/config/settings.py:202-203`.

- `AUTH_LOGIN_FAILURE_WINDOW_SECONDS = 0` raises `ZeroDivisionError` on every failed login. That is loud.
- `AUTH_LOGIN_FAILURE_FLUSH_BATCH = 0` is silent. `flush` then summarises nothing, so failures pile up in the mutable table and never reach the audit log.

Recommended fix: add both to the existing guard (each must be a positive integer). Optionally also check that every `AUTH_THROTTLES` window is positive.

### F4. The value of `ip_prefix` is not checked when the event is written. Severity: Low.

Files: `backend/audit/payloads.py`, `backend/accounts/login_failures.py:54-65`.

Only `login_failures` builds this key today, and it builds it correctly. The relaxed guard means a future caller could write a full address under `ip_prefix` and no test would notice.

Recommended fix (defence in depth): in `payloads.enforce`, accept `ip_prefix` only if it is `unknown`, an IPv4 network ending in `/24`, or an IPv6 network ending in `/48`. Add a test that `/32` and `/128` are refused.

### F5. Some MFA paths take lockout slots and never give them back. Severity: Info.

File: `backend/accounts/mfa_views.py`. Affected outcomes: `MfaChallengeError` after the gate (a parallel request used the challenge), and `MfaAccountUnavailable` in enrolment confirm and step-up.

Neither outcome calls `fail` or `factor_ok`, so the pair and ceiling slots stay used until the window ends. Reaching these paths needs a valid challenge or session (the correct password), so an outsider cannot use this to push a victim's ceiling. Optional: refund on these outcomes.

### F6. Usability notes that follow from the owner's design. Severity: Info.

- A correct password for an MFA account keeps its pair slot until MFA completes. Five abandoned MFA steps lock that user's own network for 15 minutes.
- A successful login clears the pair for its network. An attacker who shares that network (office NAT, the same /64) gets a fresh 5 guesses after each legitimate login. The ceiling is unaffected. This was already noted in S2-01.
- `refresh_ip` (60 per 15 minutes) is now shared by a whole IPv6 /64, the size of a typical office LAN. Offices on IPv4 NAT already share one address. Sizing note under I4.

### F7. A narrow race in `record` gives a 500 instead of a 401. Severity: Info.

File: `backend/accounts/login_failures.py:87`.

The sequence: `get_or_create` hits the unique constraint, a sweep deletes the row before the re-read, and Django then re-raises the `IntegrityError`. The request returns 500. This failure was already counted by `lockout.fail`, so the lock is unaffected, but it is missing from the summary. Both known and unknown emails can hit this, so it is not an enumeration channel. The failure is loud and acceptable. Optional: catch it inside the retry loop.

### F8. Note for the future audit hash-chain task. Severity: Info.

File: `backend/accounts/login_failures.py:114-140`.

`flush` writes events for several tenants in one transaction, in `window_ends_at` order. The planned per-tenant advisory lock (`audit/README.md`) would let two sweeps take tenant locks in opposite orders and deadlock. When that task lands, take the locks in tenant order or flush one tenant per transaction. Nothing to do now.

### F9. A settings comment is out of date. Severity: Info.

File: `backend/config/settings.py:183`.

It still says wrong MFA codes count against `login_account` "one lockout per account". They now count in the pair and the ceiling. Update the comment.

### F10. Unknown-email reset requests still write one platform row each. Severity: Low. Follow-up, not in this PR's scope.

File: `backend/accounts/views.py:440-446`.

`auth.password_reset_ignored` is written once per request. Per IP it is capped at 10 per hour by `reset_ip`, but a distributed attacker can grow it without limit, the same class of problem as F4. It was there before this PR and F5 did not ask about it. Suggested: aggregate it with the same mechanism in a later task.

## Adversarial questions answered

- **IP rotation.** Within a /64, rotation does not help: one bucket. Across /64s or IPv4 addresses, each new network gets 5 guesses, but the ceiling caps the total at 20 per window. Through /24s or /48s, rotation creates summary rows, one per network per window (intended), plus lock rows (F1).
- **`::ffff:a.b.c.d`.** Counts as the IPv4 address in both the bucket and the prefix.
- **Zone ids.** Removed when the network is computed.
- **`AUTH_TRUSTED_PROXY_COUNT` of 0 behind a proxy.** Every client gets the proxy's address. The pair then acts as an account-wide lock (S2-01 behaviour, so one IP can lock out the victim) and `login_ip` becomes global.
- **Hop count too high.** The client picks its own bucket, so the pair and every per-IP limit stop working. The ceiling still holds.
- **Many or garbage `X-Forwarded-For` entries.** Only the N-th entry from the right is used. Garbage there comes only from the proxy (F2, I3).
- **Ceiling give-back.** It cannot be used to reset or dodge the ceiling for guesses from other IPs. Each success refunds exactly its own slot in the same window.
- **Lockout DoS (owner's trade-off).** From 4 IPv4 addresses, or 4 /64s (one /56 gives 256), an attacker sends 20 guesses per 15 minutes and keeps a named account locked everywhere, even against the correct password. A completed reset lifts every lock, but the attacker can re-lock straight away. The attacker can also use up the victim's `reset_account` budget (3 per hour, keyed by email) so the victim gets `rate_limited` when asking for a reset. So during a sustained attack the victim has no way in. Against a single source the design is better than S2-01. Against a distributed attacker it is about the same. See O1.
- **Enumeration.** No difference in body, status, `Retry-After` or database work between known and unknown emails, on either lock or on reset. The MFA step is reached only with a correct password.
- **Races.** Counters are atomic F() updates taken before the check. Locks are conditional UPDATEs, so exactly one caller sees `just_locked`. A reset racing an in-flight failure can at most drop one count (negligible). There are no new user-row locks.
- **Aggregation.** Growth is bounded by distinct networks, users and windows, apart from F1. Flush is idempotent. Fixed windows are aligned to the epoch in UTC. A failure recounted after its row was summarised can produce a second small summary for the same ended window. Nothing is lost.
- **Prefixes as personal data.** A /24 or /48 linked to a user id is still personal data. It is kept for 7 years (NFR-9 retention) and, because `auth.login_failed` is tenant-routed, tenant admins can see it. See O3.

## Owner decisions (not chosen here)

- **O1. Hard lock versus delay at the ceiling.** The S2-01 F6 option 2 text read "a higher account-wide ceiling ... that only adds delay". The PR implements a hard lock everywhere, which keeps the named-account DoS described above possible. Options:
  - (a) keep the hard lock (implemented);
  - (b) at the ceiling, add progressive delay instead of a hard lock;
  - (c) hard lock, but let a network or device that recently completed a login, or MFA, pass the ceiling (more code, new state to protect);
  - (d) also stop an attacker from using up a victim's `reset_account` budget, for example by keying that limit per (email, IP) plus a higher ceiling.
- **O2. Numbers.** 20 per 15 minutes with a 15-minute lock allows about 1,900 distributed guesses per day per account. S2-01 allowed about 480. My S2-01 example was 30 per hour, about 720 per day. Consider a 1-hour ceiling window or a longer ceiling lock. These are the PR's option 1.
- **O3. `ip_prefix` in the audit log.** The 7-year, never-erased log would hold /24 and /48 prefixes linked to user ids, and tenant admins could read them. Confirm this, or choose a keyed hash or no network at all. This is the PR's option 4. The test comment's "asked for by the owner" needs the owner's confirmation.
- **O4. The PR's options 2, 3 and 5 to 7.** I agree with the implemented defaults: a success does not clear the ceiling, /64, no identifier for unknown emails, summary at window end, no automatic retry of the reset email.

## Infra items (before first deploy)

- **I1.** Schedule `accounts.flush_login_failures` (Celery beat or a cron service). Without it, the last window's failures stay in a mutable, non-audit table until the next failed login, and possibly forever. Required before first deploy.
- **I2.** A Railway worker service and an email provider (S2-01 human items). Without a worker, `delay()` succeeds and no reset email is ever sent, with no error to the user. Add a health signal for queue depth or task failures.
- **I3.** S2-01 F2: set the hop count and write the runbook. Also confirm that the proxy's `X-Forwarded-For` entry is a bare IP (no port, no brackets) and that the service cannot be reached without going through the proxy.
- **I4.** Sizing note: `refresh_ip` per NAT address or IPv6 /64 for offices with more than about 40 active users.

## Required before merge

- F1, then a security re-review.

## Status

BLOCKED until F1 is fixed and re-reviewed. F2, F3 and F4 are recommended in the same pass. F5 to F10 are informational or follow-ups. After this review, the human reviews the PR line by line and merges it (Security-critical).

---

# Re-review 1: head `80d2db5` (2026-12-23)

- Reviewed: the commits since `45494cb`: `f672163` (the security fixes), `bf7ef63` and `34b22b1` (merges of `origin/main`, which brought in S2-25 OpenAPI), and `80d2db5`. I also re-read the full `git diff origin/main...origin/task/S2-27-lockout-policy`.
- CI on `80d2db5`, as reported by the coordinator: backend tests 2139 passed on PostgreSQL 16. I did not run anything.
- Owner decision, 2026-12-23: "Usemos las decisiones default". These are now DECIDED as built: the numbers (5 per pair, 20 for the ceiling, 15-minute windows and locks), the hard lock at the ceiling, /24 and /48 `ip_prefix` in the audit summary, no identifier for unknown emails, summary at window end, and no reset-email retry. O1 (an attacker can keep a named account locked) is recorded below as an accepted risk, not a blocker.

## Verdict: BLOCKED (one required fix, R1: the test that guards against account enumeration was weakened)

All original findings are fixed, and I found no new problems in the code. What blocks is the edited parity test, which should be made exact with a frozen clock (R1). It is a test-only change of a few lines. Once it is made I can approve after checking only that test.

## Original findings

- **F1 (Medium): fixed.**
  - `views.note_locks` (`views.py`, new helper): a real account (active or not) still gets an immediate `auth.account_locked`. An email with no account is counted instead through `login_failures.record(None, "locked_account_ip" | "locked_account", address)`.
  - Both lock call sites in `LoginView` use the helper: the refusal in `begin` and the failure path. The MFA views only ever see real users, so `emit_locks` stays correct there.
  - The new test `test_many_unknown_emails_locked_from_one_24_write_a_constant_number_of_rows` covers 40 emails × 5 failures from 10 addresses in one /24. It checks that nothing is written at once and that exactly 2 rows are written per window (`invalid_credentials`: 200, `locked_account_ip`: 40). That is the bound F1 asked for.
  - `test_platform_unknown_lock_events_carry_no_identity` was rewritten, not deleted. `test_known_account_lock_events_are_still_immediate` pins the known-account path.
  - `record` refuses any reason outside `REASONS`.
- **F2 (Low): fixed, see the shared-bucket analysis below.**
- **F3 (Low): fixed.** Startup refuses a non-positive or non-integer window or flush batch, and any non-positive `AUTH_THROTTLES` limit or window. A test runs the real settings source with each bad value and expects `RuntimeError`.
- **F4 (Low): fixed for the auth path and the platform log, with one gap left (N1).** `payloads.enforce` now applies `VALUE_RULES["ip_prefix"]` in every event type that lists the key. It accepts only `unknown`, or a canonical network with zero host bits that is exactly /24 (IPv4) or /48 (IPv6). `None` is refused too. Tests cover twelve bad values and the three good forms.
- **F7 (Info): fixed.** `IntegrityError` from `get_or_create` is caught inside the bounded loop.
- **F9 (Info): fixed.** The settings comment is updated.
- **F5, F6, F8 and F10** were informational or follow-ups, and stay as written above.

## The specific questions

**Does the shared `unparseable` bucket let one malformed-header client lock out the others?**
Yes, but only clients whose own address cannot be parsed, and this is acceptable.
- With `AUTH_TRUSTED_PROXY_COUNT = 0` the value is `REMOTE_ADDR`, which the server always sets.
- With a correct hop count, the entry used is written by the trusted proxy. A client cannot make its address unparseable, so the bucket is empty in a correct deployment.
- If the hop count is too high, the attacker controls the entry, but then it can pick a fresh valid IP on every request anyway (the S2-01 F2 problem). Sending garbage only lets it hurt other garbage senders, and no legitimate client sends garbage.
- If the proxy writes something unexpected, every client shares the bucket. That is the same as the "hop count 0 behind a proxy" case: a site-wide `login_ip` limit and the S2-01 lock behaviour. It is loud, with a warning on each such request that leaves the value out (tested). It fails closed.

The parser:
- Ports are dropped (`IPv4:port`, `[IPv6]:port`), so changing the source port does not create new buckets (tested).
- Brackets around IPv4, trailing junk, a non-digit port and an empty value are all refused.
- IPv4-mapped IPv6 addresses still become IPv4.
- `ip_prefix` uses the same parser, so the lock bucket and the reported prefix always agree.

The per-request warning can make logs noisy during a misconfiguration. That is acceptable, and it is the point of the warning.

**Equal work for known and unknown emails.**
Responses are still identical: same status, codes, body and `Retry-After` logic. The database work is comparable but not identical, and only on the one request that puts a lock on.
- Known account: `get_active_tenant` plus one audit INSERT in its own transaction.
- Unknown email: `get_or_create` (a SELECT, then an INSERT or UPDATE) plus a flush SELECT ... SKIP LOCKED that is usually empty.

Both are 2 to 4 small queries. The difference is within normal request jitter. Each sample costs the attacker a full pair lock (5 attempts and one network, at most about 4 samples per network per 15 minutes), and the ceiling caps the total. I record this as a residual timing difference (Info, N2), not a finding to fix. Every other failure already did the same `record` and flush for both kinds of email before this change.

**Can the account-0 summary suppress or merge real accounts' events?**
No.
- `user_id = 0` is used only when the email matched no row. Real ids start at 1 (`BigAutoField`), and the `known` lookup includes inactive users.
- The unique key `(user_id, reason, ip_prefix, window)` keeps account-0 rows apart from every real account's rows.
- The lock reasons are written only by `note_locks` for `user is None`.
- A real account's failures and locks never pass through account 0. Its locks stay immediate events, its failures stay in its own rows, and nothing an attacker sends to an unknown email changes them.

**Can the `IntegrityError` retry loop forever?**
No. `continue` uses up one of the `_RETRIES = 3` turns of a `for` loop, then `FailureNotCounted` is raised (loud). `get_or_create` creates the row inside its own savepoint, so the caught error never leaves a transaction broken. A side note: a permanent `IntegrityError`, for example from a schema fault, would surface as `FailureNotCounted` without the original error attached. That is still loud and only a diagnostic inconvenience.

**Can another event type bypass the F4 check by writing `ip_prefix`?**
Not through the platform log or the auth `emit` path:
- `VALUE_RULES` is applied to the key, whatever the event type.
- `test_no_listed_key_looks_like_a_secret_or_personal_data` pins the full key set and that exactly one listed key contains "ip".
- `UNRESTRICTED_EVENT_TYPES` must be empty, and a test checks that no production code names it.

One gap, which existed before this PR: see N1.

**Does the merge with S2-25 change behaviour?**
No. `git diff origin/main...` lists only the 19 S2-27 files. `openapi.yaml`, `schema.py` and the `extend_schema` decorators come from `main`. The only overlap is `PasswordResetRequestView`: the builder moved the S2-27 explanation from the docstring into a comment, so the public OpenAPI description stays exactly as `main` has it, and `openapi.yaml` is unchanged. This is documentation only. The view's logic is the one reviewed above.

## New items

### R1. The known-versus-unknown parity test no longer compares `retry_after`. Severity: Low (a security test was weakened). REQUIRED, blocks merge.

File: `backend/tests/test_lockout_policy.py`, `test_unknown_and_known_emails_behave_identically_through_both_locks`.

The coordinator described the change as a one-second tolerance. The code does something weaker:

```python
close = None if seconds is None else 890 <= seconds <= 900
out.append((response.status_code, body, close))
```

It allows a 10-second window and reduces the value to a boolean before the known and unknown runs are compared. A systematic difference of up to 10 s between known and unknown accounts would pass: for example, known accounts locked for 891 s and unknown ones for 900 s. A retry-after measured from a different starting point would also pass. Today's code has no path that depends on whether the account exists before the lock time is computed: `attempt` and `register_failure` run the same code for both, and `note_locks` runs after. So there is no live leak. But this test exists to catch such a leak if one is introduced later, and it now cannot. The rest of the test (status, body without `retry_after`, and the header matching the body) is still exact.

Required fix (backend-dev):
- Freeze time in this test so `retry_after` is deterministic, and compare it exactly between the two runs, as before.
- The existing `clock` fixture is an offset on the real clock, not a freeze. Add a small fixed-instant patch of `django.utils.timezone.now` for this test, or a `frozen_clock` fixture.
- The `Retry-After` header must still equal the body value.

Do not widen the tolerance. Once the time is frozen, no tolerance is needed.

### N1. Tenant `record_event` does not apply the payload allowlist or the value rules. Severity: Low. Existed before this PR. Follow-up, not a blocker.

File: `backend/audit/services.py:112` (`record_event`).

Tenant events written through `accounts.audit_events.emit` are checked, because `emit` calls `enforce`. A direct `record_event` call from any other domain could store any key, including an IP address, in the 7-year tenant log. The "checked at write time, whoever writes" claim is therefore true for the platform log and the auth path only. Suggested follow-up: have `record_event` apply `VALUE_RULES`, and refuse keys that look like an IP address, even where the full per-type allowlist does not apply yet.

### N2. Residual timing difference on the request that puts a lock on. Severity: Info.

See "Equal work" above. It is accepted, and there is nothing to do.

### Cosmetic

In `test_an_unknown_reason_is_refused`, the line `assert login_failures.ip_prefix("") == "unknown"` ended up after the `pytest.raises` block of another test, because of a diff hunk. It still runs and still passes. It belongs in `test_ip_prefix_is_truncated_never_a_full_address`.

## Accepted risks (owner decision 2026-12-23, "Usemos las decisiones default")

- **A1 (was O1).** An attacker with 4 IPv4 addresses or 4 IPv6 /64s can keep a named account locked everywhere with 20 guesses per 15 minutes, even against the correct password. A reset clears the locks, but the attacker can re-lock straight away and can use up the victim's 3-per-hour reset requests. So during a sustained attack the victim has no way in. The owner accepted this.
- **A2 (was O2).** About 1,900 spread-out guesses per day per account are possible. The owner accepted the default numbers.
- **A3 (was O3).** /24 and /48 prefixes, linked to user ids, are stored in a log kept for 7 years and visible to tenant admins. The owner accepted this.

## Still required before first deploy (unchanged; infra and owner)

- I1: schedule `accounts.flush_login_failures`.
- I2: a worker service and an email provider.
- I3: the proxy hop count, and confirmation of the `X-Forwarded-For` format and that the service cannot be reached without the proxy. The parser now accepts ports and brackets, but the hop count still has to be right.
- I4: `refresh_ip` sizing.

## Status

BLOCKED until R1 is fixed. N1 is a follow-up, N2 is accepted, and nothing else is open. After R1 is fixed and I re-check that one test, this PR can be APPROVED for the human's line-by-line review and merge (Security-critical).

---

# Re-review 2: head `4ec63ac` (2026-12-23)

- Reviewed: `db0ad17` (the R1 fix) and `4ec63ac` (merge of `origin/main`, which now includes S2-21, PR #32). I compared the branch tip with the tip of `main` and with the merge base.
- CI on `4ec63ac`, as reported by the coordinator: green on PostgreSQL 16. I did not run anything.

## Verdict: APPROVED

R1 is fixed. The merge changed nothing outside the S2-27 files and weakened no gate. Per CLAUDE.md, the PR now goes to the human for line-by-line review and merge (Security-critical).

## R1: fixed

File: `backend/tests/test_lockout_policy.py`.
- A new `frozen_now` fixture replaces `django.utils.timezone.now` with one fixed moment for the whole test.
- `test_unknown_and_known_emails_behave_identically_through_both_locks` again compares the known and unknown runs exactly: status, the whole body (`retry_after` included) and the `Retry-After` header. There is no tolerance.
- Each response also asserts that the header equals the body value.
- A new assertion checks that a 429 with `retry_after == 900` actually occurs, so the frozen clock really is in effect and the comparison is not trivially empty.

Is freezing the clock enough? I verified by grep:
- `accounts/throttle.py`, `lockout.py`, `login_failures.py`, `views.py` and `mfa_views.py` contain no `time.time`, `monotonic`, `datetime.now`, `datetime.utcnow`, `import time`, or `from django.utils.timezone import ...`.
- They all call `timezone.now()` through the module, so the patch reaches every call.
- `login_failures.window_of` uses `datetime.fromtimestamp` on the patched `now`, which is deterministic.

Under the frozen clock, every refused attempt computes `ceil(locked_until - now)` = 900 exactly, for both the pair lock and the ceiling. Any systematic difference between known and unknown accounts would now fail the test.

## The merge with `main` (S2-21)

- `origin/main` is an ancestor of the branch.
- `git diff origin/main origin/task/S2-27-lockout-policy` (tip against tip) lists exactly the same 19 S2-27 files as in re-review 1. Nothing else differs from `main`.
- The S2-21 changes that came in through the merge (`accounts/locking.py`, `tests/harness/endpoints.py`, `tests/harness/world.py`, and S2-21's entries in `tests/test_lock_order.py`) are byte-identical to `main`.
- `openapi.yaml` and the `.mo` files are not in the PR diff, so the regenerated files match `main`.

Gates:
- **Lock-order allowlist:** the only difference from `main` is the one reviewed `accounts/login_failures.py: 1` entry. Every entry that S2-21 added on `main` is kept.
- **Payload allowlist:** unchanged since re-review 1. The exact key set is pinned, exactly one key contains "ip", the `ip_prefix` value rule applies, and the unrestricted-types list must stay empty.
- **Cross-tenant harness:** identical to `main`. S2-27 adds no endpoints.

Migrations: `accounts` has `0008_mfa` on `main` and this PR adds `0009`. There is a single leaf, which matches the builder's `makemigrations --check` claim. S2-21's migrations are in other apps.

## Open items carried forward (none blocks merge)

- **Follow-up N1 (Low, existed before this PR):** tenant-log events written directly with `record_event` skip the payload allowlist and the value rules.
- **N2 (Info, accepted):** a small timing difference on the request that puts a lock on.
- **Cosmetic:** the misplaced `ip_prefix("")` assertion is still in `test_an_unknown_reason_is_refused`.
- **Accepted risks A1 to A3** (owner, 2026-12-23): a named account can be kept locked, about 1,900 spread-out guesses per day per account, and /24 and /48 prefixes kept 7 years.
- **Before first deploy (infra and owner):**
  - I1: schedule `accounts.flush_login_failures`.
  - I2: a Celery worker service and an email provider.
  - I3: the proxy hop count and the `X-Forwarded-For` format.
  - I4: `refresh_ip` sizing.

## Status

APPROVED by security. Next step: the human's line-by-line review and merge.

---

# Follow-up review: schedule for the failed-login summary, head `2a23365` (PR #67, 2026-12-27)

Branch `claude/project-thread-w6lzep`, diff `origin/main...2a23365`. The change adds `accounts.flush_login_failures` to `CELERY_BEAT_SCHEDULE`, every 5 minutes with a 4-minute expiry, one test, and runbook text. The summary code itself changes only in a comment.

**Method.** Code reading, plus runs on a copy of 2a23365 with a private Redis and PostgreSQL 16, connected as the restricted role `inventory_app`. 72 queue, aggregation and lock tests passed. I did not run the full suite or wait for a real `beat` tick. CI must be green before merge.

## Verdict: APPROVED

**I1 is closed.** It takes effect once `beat` and the default worker run in production, which stays part of S3-10. No finding needs a change in this PR.

## What was checked and held

| Question | Result |
|---|---|
| Queue | The router sends the task to `celery`. `CELERY_TASK_ROUTES` names only the two import tasks, and an existing test pins this |
| Overlapping or duplicate runs | Nothing lost or counted twice. For 25 seconds, 6 threads recorded failures while 4 ran `flush_all`, with 1-second windows: 6,168 recorded, 6,168 summarised, no error, no deadlock. Rows are locked with `skip_locked`, and the event and the deletion share one transaction |
| Expired run | Loses nothing. A real worker discarded an expired message, the 20 rows stayed, and the next run summarised all 20 |
| Failed run | Loses nothing. With an error in the middle of a batch, no event was written and all 60 rows stayed. The next run wrote 60 events. The failed task is in the worker log |
| Worker or `beat` down | Rows wait in the table. Old messages expire, so no backlog of runs builds up |
| Throughput | One run summarises at most 5,000 windows, and took 2.7 seconds here. That is 60,000 an hour from the schedule alone. Each new failure also summarises up to 50 ended windows itself, more than it can create, so a backlog shrinks during an attack too |
| Is 5 minutes enough? | Yes. Windows last 15 minutes, so a failure reaches the audit log at most about 20 minutes after it happened, when the services run and there is no backlog. Locks of real accounts are still written at once |
| Password-reset emails on the same worker | Not delayed in a way that matters: a full run takes seconds |
| Database role | `inventory_app` can lock and delete the counter rows and insert the events. No grant changes |
| Runbook | Correct. It also says that failed logins can stay out of the audit log when `beat` stops |

## Info, no change required

- The runbook says "one event per account and network". It is one per account, network and reason, and all unknown emails count as one account.
- The runbook warns against relying on duplicate runs being harmless for tasks other than the sweep. For this task they are harmless too.
- A row that can never be written would be first in every batch and stop all later summaries. I found no such row, and the failed task would show in the log every 5 minutes. Nobody is alerted yet; that belongs with the job-health view (NFR-9).
- S3-10 in `docs/backlog.csv` still lists scheduling this task. It can be ticked off after the merge.
