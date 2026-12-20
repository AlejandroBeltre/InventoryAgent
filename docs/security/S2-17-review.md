# Security review: S2-17 platform audit log (PR #17, branch task/S2-17-platform-audit-log, commit 952707d)

Reviewer: security agent. Scope: `backend/audit/{models,services,context,exceptions,checks}.py`, migrations 0003 and 0004, `backend/config/settings.py` (TENANT_EXEMPT_MODELS), `backend/tests/test_audit.py` (diff), `backend/tests/test_platform_audit.py`, against CLAUDE.md rules 3 and 5, SOW FR-A5 and NFR-4, `docs/security/S1-10-review.md` (F10 origin, whole review applied to the sibling table) and `docs/security/S2-12-review.md` (grants script and its fail-closed list).

## Verdict: APPROVED (not blocked), with conditions

The table is correctly append-only at all three layers, a tenant request cannot reach it, and I could not read or forge a row from tenant-reachable code. Nothing in this PR is reachable by a user today: there are no callers of `record_platform_event` and no endpoints. I found no Critical or High issue.

The blocking-grade risk is in the future, not now: once the first caller lands, a secret written to this log can never be removed (F2). So the conditions below are hard gates on the NEXT task, not on this merge. F1 and F3 are medium, small, and should be fixed in this PR by `backend-dev` if they can be (they do not block the merge). Per CLAUDE.md the human still reviews this Security-critical PR line by line and merges it.

| # | Severity | Finding | Owner | Gate |
|---|---|---|---|---|
| F1 | Medium | Locking manager is bypassed by subquery forms (`Exists`, `__in`, `Subquery`): full read including payload, also inside a tenant context. The "every read form" claim is false | backend-dev | fix in this PR (or correct the claim); runtime fix before any non-audit code may name the model |
| F2 | Medium | Secrets tripwire is a weak denylist; no payload size or depth cap; log is irreversible | backend-dev | per-event-type payload allowlist before the FIRST caller; caps in this PR |
| F3 | Medium | No model-derived cross-check that every audit table is in `PROTECTED_TABLES` and in the grants list (S2-12 F2 follow-up, assigned to S2-17) | backend-dev (+ infra after S2-12 merges) | this PR for the model-derived half; SQL half when both branches are on main |
| F4 | Low | `ProtectedError` exposes whole platform rows and existence; PROTECT blocks user deletion forever; payload personal data can never be erased | human decision | before first caller that stores an email or name |
| F5 | Low | Forgery by design: raw SQL, `_insert`, `loaddata`, historic models in migrations, privileged role; only AST name bans and the (undecided) hash chain | human decision | later |
| F6 | Low | `event_type` accepts a trailing newline (regex `$`); same in `record_event` | backend-dev | this PR or next |
| F7 | Low | `AUDIT_EVENT_ALLOWLIST` now exempts the whole of `config/settings.py` from the tenant-log bans, pinned only for platform names | backend-dev | this PR |
| F8 | Info | Operator read policy: recommendation below | human | decision |
| F9 | Info | Postgres tests use `SET ROLE`; I verified the real login role | none | none |

## What I ran

Scratch worktree of commit 952707d, venv `.venv`, `DJANGO_DEBUG=1`, plus a throwaway `postgres:16-alpine` container (`sec17-pg`, port 55461, removed afterwards; no other container touched).

- Full suite as claimed: 609 passed, 10 skipped on SQLite; 614 passed, 5 skipped on Postgres 16. `manage.py check` clean (tenants.E001 to E004 included). `makemigrations --check` clean.
- Real login role, not `SET ROLE`: created `inventory_app` and applied the S2-12 `db-create-app-role.sql` and `db-grants.sql` (from branch task/S2-12-two-role-postgres) after `migrate` as owner.
  - As `inventory_app`: SELECT works; INSERT works (by design); UPDATE, DELETE, TRUNCATE denied (42501); `ALTER TABLE ... DISABLE TRIGGER` denied (not owner); REFERENCES and TRIGGER privileges false; USAGE on `audit_platformauditevent_id_seq` true.
  - `check --deploy --fail-level ERROR` as `inventory_app` with `AUDIT_REQUIRE_RESTRICTED_ROLE=1`: no `audit.E001`.
  - As owner: `audit.E001` lists UPDATE, DELETE, TRUNCATE and column-level UPDATE on BOTH tables, message format and id unchanged.
  - Owner disables one platform trigger and drops the other: `audit.E001` reports "trigger ... is missing" and "is not enabled (tgenabled='D')" for the platform table. Granting column-level UPDATE: reported.
  - Created `audit_future`: the S2-12 grants script aborts ("audit table(s) not in append_only_tables: audit_future").
- Adversarial tests (a temporary test file in the scratch worktree, deleted with it).

## Findings

### F1. MEDIUM. The read lock does not cover subquery forms
`backend/audit/models.py:132-189` (`PlatformAuditQuerySet._fetch_all/iterator/count/exists/contains/aggregate/explain`), README "Reading" section, test list `READS` in `backend/tests/test_platform_audit.py:303-330`.

The lock is installed on the places where a queryset materialises ITS OWN rows. A platform queryset used as an expression inside another model's query is compiled into SQL and never materialised, so it never calls `_require_read`. Reproduced, inside `tenant_context`, with the default manager (`PlatformAuditEvent.objects`, locked):

- `User.objects.annotate(has=Exists(P.objects.filter(actor=OuterRef("pk"))))` returned `[('u@example.com', True)]` (existence oracle per user, the S1-12 membership-join pattern).
- `User.objects.filter(pk__in=P.objects.filter(event_type=...).values("actor"))` returned the user.
- `User.objects.annotate(x=Subquery(P.objects.filter(actor=OuterRef("pk")).values("payload")[:1]))` returned `{'k': 1}`: the payload itself, from the locked manager, in a tenant context.

So "every read form raises PlatformAuditReadForbidden (26 forms tested)" is false, and `read_as_platform_operator`'s tenant-context refusal can be skipped. Exposure today is nil: building these needs the model name (or `_base_manager`/`internal_reads`), which `test_nothing_outside_audit_names_the_platform_log` bans in production code, and no caller exists. The reverse path itself is closed correctly: `related_name="+"` gives no reverse lookup (`User.objects.filter(platformauditevent__isnull=False)` raises FieldError; verified, and `_meta.related_objects` hides it).

Required fix (backend-dev): (a) in this PR, correct the README and the docstring so they say the runtime lock covers materialisation only and that subquery, `__in` and join forms are blocked only by the AST ban; add a test that pins the known limit, like `test_limit_a_queryset_made_outside_a_tenant_keeps_working_inside_one`; (b) preferably also close it at runtime: override `resolve_expression` on `PlatformAuditQuerySet` to call `_require_read()` (covers `__in=qs`), and add a guard for `Exists`/`Subquery`, which read `queryset.query` directly (for example make the locked queryset's `query` access refuse via a `_query`-based property that internal `_clone` bypasses, or a small `Exists`/`Subquery` check in the AST test plus a runtime assertion in `PlatformInternalManager`); add these forms to `READS`. If (b) proves invasive, keep (a) and treat the AST ban as the control of record.

### F2. MEDIUM. Secrets tripwire is a denylist; the log is irreversible; no size or depth bound
`backend/audit/services.py:135-166, 197-205`.

The tripwire works for what it names (case-insensitive substring of any key at any depth, through lists and tuples; `PASSWORD`, `new_password`, `nested[0].otp` all refused). Accepted in my run, all of which are plausible secret carriers: keys `passphrase`, `jwt`, `bearer`, `cookie`, `dsn`, `database_url`, `access_key`, `signing_key`, `key`, `hash`, `pwd`, `pin`, `mfa_seed`, `sessionid`, `pass-word`, `Pass Word`, a Cyrillic-homoglyph `password`; and any value regardless of key: `{"note": "Bearer eyJ..."}`, a JSON string `'{"password":"x"}'`, a URL with embedded credentials. It also has false positives (`secret_free` and anything containing `otp`, such as `hotpath`, is refused). No cap on payload size (5 MB accepted) and a 3000-deep payload fails with a raw `RecursionError`, not `InvalidAuditEvent`.

Why it matters more than for `AuditEvent`: this table is append-only and the app role cannot delete, so a secret that gets in stays in every backup forever. A denylist cannot give that guarantee. `snapshot()` (also usable for platform events) only drops `password`.

Required fix (backend-dev):
1. In this PR: normalise keys before matching (NFKC, casefold, strip non-alphanumerics), enlarge the fragment list (passphrase, pwd, jwt, bearer, cookie, session, dsn, database_url, connection_string, access_key, signing_key, encryption_key, seed, hash, salt), add a value check for obvious carriers (JWT shape, `Bearer `, `scheme://user:pass@`), cap serialised payload size (suggest 16 KB) and depth (suggest 8), raising `InvalidAuditEvent`.
2. Before the FIRST caller (hard gate, in whatever task adds one, likely tenant creation or password change): a per-`event_type` payload allowlist (registry `event_type -> permitted keys`), refused if the event type is not registered or a key is not allowed. Callers pass server-built values, never request bodies or `snapshot(user)`.

### F3. MEDIUM. Nothing derives "every audit table is protected" from the models
`backend/audit/checks.py:42-62`, `backend/tests/test_platform_audit.py:614-618` (hard-coded equality with a literal list).

`PROTECTED_TABLES` is a hand-written tuple. S2-12 F2 asked S2-17 for a single source of truth and a test that fails when a future audit table is missing. A third audit table that is in the S2-12 grants list but not in `PROTECTED_TABLES` would pass `check --deploy` without being verified (the grants script's name-based abort only guards the SQL side). The S2-12 grants script itself does list `audit_auditevent,audit_platformauditevent`, matches what the PR README describes (SELECT, INSERT, USAGE on the sequence, everything else revoked, PUBLIC revoked) and fails closed on an unlisted `%audit%` table (verified above). The S2-12 branch is not on main yet, so the SQL file is not readable from this branch.

Required fix (backend-dev): now, a test that derives the set of tables from the app registry (every model in `audit` plus any whose `db_table` contains `audit`) and asserts it equals `{t.table for t in PROTECTED_TABLES}`, and that every table in `PROTECTED_TABLES` has its Postgres and SQLite triggers installed. After both PRs are on main (whoever merges second): parse `append_only_tables` from `.github/scripts/db-grants.sql` and assert it equals the same set. Open that as a task if S2-12 merges first.

### F4. LOW. PROTECT on `actor`: acknowledged, but the consequences are wider than "users cannot be deleted"
`backend/audit/models.py:236-243`, README open decision 4.

PROTECT is the right choice (SET_NULL or CASCADE would UPDATE or DELETE rows; verified user deletion raises `ProtectedError` and the rows survive). It is acknowledged in the README. Three consequences to record:
- `ProtectedError.protected_objects` holds the full `PlatformAuditEvent` rows (payloads included; reproduced), and its message names `PlatformAuditEvent.actor`. Any future code that deletes a user must not serialise, log or return that exception (no user-deletion endpoint exists today; `UserQuerySet.delete` already refuses members). Error trackers capturing locals would capture the rows.
- Payloads are immutable. Personal data placed in a payload (email, name) can never be erased. Prefer ids over values; F2's allowlist should forbid personal data.
- Retention and erasure are an unmade decision.

Required: human decision on retention and erasure (SOW is silent); backend-dev to add a note to the README contract that nothing may catch and render `ProtectedError`.

### F5. LOW. Forgery and read paths that exist by design
INSERT is granted to the app role (NFR-4), so these all work and none is a regression versus `AuditEvent`: raw SQL read and INSERT from a tenant context (reproduced; no production raw SQL exists except `core/health.py` `SELECT 1`), `qs._insert([...])` on a locked queryset (reproduced, bypasses the Python gate), `serializers.deserialize(...).save()` and therefore `loaddata` (reproduced: it calls `Model.save_base` directly, bypassing the override; a row with a chosen pk was inserted), and historic models in migrations (migration 0003 registers plain managers, so a data migration using `apps.get_model` gets an unguarded model). The DB triggers still block overwriting or deleting any of them. Static AST bans cover the names; dynamic access (a future generic endpoint that takes a model label from a request, or `apps.get_models()` loops with `_base_manager`) is not covered and must be rejected in review. A raw-INSERT forgery or a privileged role is only detectable with the hash chain (README open decision 3, human decision). `ProtectedError` aside, `record_platform_event` cannot be reached with a forged actor or target from a tenant action today because nothing calls it; its contract is that the CALLER supplies `request.user` or None and server-chosen `event_type`, `target` and payload. Note that `target` is any saved instance with no tenant comparison (by design, documented). Callers' PRs must be reviewed against this.

### F6. LOW. Trailing newline accepted in `event_type`
`backend/audit/services.py:47-55`. `EVENT_TYPE_RE.match` with `$` matched `"a.b\n"` and stored it (reproduced). Immutable log, so a newline in a text log line or CSV export cannot be cleaned later. Same in `record_event` and `CORRELATION_ID_RE` (the latter then fails at 65 characters on Postgres only). Fix: `fullmatch`, or `\Z`, for all three regexes, with a test. backend-dev.

### F7. LOW. The test allowlist change is wider than its justification
`backend/tests/test_audit.py:433`. I confirmed nothing else was weakened: the evasion list gained twelve platform snippets, the `EVENT_MODELS` generalisation only adds names, and `PRIVATE_NAMES` gained the two platform gate names. But `AUDIT_EVENT_ALLOWLIST = {"config/settings.py"}` skips the entire file for the construction ban on the tenant `AuditEvent` too, and the pin test (`test_the_settings_mention_is_only_the_exempt_label`) only looks for platform fragments. A later edit adding `audit.AuditEvent` to settings, or any model construction there, would pass. Fix: extend the pin to assert that every string constant in `settings.py` containing `audit` (any case) is exactly `audit.PlatformAuditEvent`, or exempt only that one string node instead of the file.

### F8. INFO. Item 6, operator reads: recommendation (human decides)
`read_as_platform_operator(operator=user)` authorises nothing: any code outside a tenant context can pass any saved active user (a Celery task or a command), and the app role can SELECT the table anyway. It is a seam, not a control; the controls are "no endpoint" and the AST bans.

Recommendation: option (a), a management command inside `audit/` (the only package allowed to name the model), run by the human, no HTTP surface, for the MVP. Reasons: the SOW has no platform-operator role (adding one is an RBAC decision, option b), the volume of platform events is small, and a command cannot be reached by any request. Use a read-only database role (option c) for ad hoc inspection in addition, since it needs no code. Defer the staff endpoint until a real operator role exists (that is a separate Security-critical task: explicit role, MFA, not `is_staff`).

Audit the reads: yes. The command should write one platform event per read (`platform_audit.read`, filters used, row count, operator) in the same transaction, so a read-only DB role is not suitable for the audited path. Without it, the log has an unobserved reader. Also make `read_as_platform_operator` require the call to come with that command (for example, take the command's own context gate rather than a user object) so the seam stops looking like authorisation.

### F9. INFO. Items 4, 5, 7: verified
- Triggers (migration 0004): Postgres BEFORE UPDATE or DELETE row trigger and BEFORE TRUNCATE statement trigger, SQLite update, delete and replace guards, unknown vendors fail the migration. Verified on Postgres: UPDATE, DELETE and TRUNCATE refused, including for the owner.
- `checks.py`: both tables covered for table-level UPDATE, DELETE, TRUNCATE, column-level UPDATE, trigger existence and `tgenabled = 'O'`, and `session_replication_role`; error id `audit.E001` and warning id `audit.W001` unchanged; message formats unchanged (`role 'x' has UPDATE on <table>`, `trigger <name> is missing`, `... is not enabled (tgenabled=...)`); `TABLE` kept for callers; the missing-table message is now per table. Hint text changed to name both tables. No regression.
- Tenants checks: `audit.PlatformAuditEvent` in `TENANT_EXEMPT_MODELS` is the correct classification (it has no tenant). E001 to E004 still pass; E004 is satisfied by the exempt entry only, so nothing but `test_the_model_is_not_tenant_scoped_and_is_listed_as_exempt` stops someone adding a `tenant` field or a scoped manager later. Judged acceptable. The exempt list is security-adjacent; the human should read that one-line diff.
- Postgres tests prove the grant behaviour with `SET ROLE` from a superuser connection (known gap). I closed that gap manually with a real login role and the S2-12 grants (see "What I ran"); S2-12 CI does the same via `check --deploy` as the app role, which now covers both tables.
- Not found: a path for a tenant user to read the table through DRF, admin (not installed), contenttypes, pickling (a locked queryset refuses to pickle), `values`/`select_related`/`prefetch` from another model (no relation reaches it), or `_base_manager` from tenant-reachable code (needs the model class, AST-banned). `internal_reads` can read by design; the collector needs it.

## Human-only items
1. Merge of this Security-critical PR after a line-by-line read, including the `config/settings.py` one-line change.
2. Operator read policy (F8) and whether reads are audited.
3. Retention and erasure of platform events, and whether to build the hash chain (README decisions 3 and 4; F4, F5).

## Items assigned to later tasks
- First caller of `record_platform_event` (tenant creation, password change): per-event-type payload allowlist (F2.2); reviewed against the caller contract in F5; its security review checks that actor, target and event type are never request-supplied.
- After S2-12 and S2-17 are both on main: grants-list-versus-`PROTECTED_TABLES` test (F3, second half). S2-14 (test DB reset) should confirm its recreate-database approach handles the second audit table (it sets up transactional tests that would otherwise fail on TRUNCATE).
- Operator read command (F8): its own task, Security-critical.

Re-review: required only if backend-dev changes `services.py` or `models.py` beyond F1 to F3, F6 and F7; send the diff.
