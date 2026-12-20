# Security review: S1-10 append-only audit log

- PR: #8, branch `task/S1-10-audit-log`, head `12c4124`
- Reviewer: security agent. Date: 2026-12-20.
- Method: static read of the full diff, plus a run of `tests/test_audit.py` (32 passed, 3 skipped) and adversarial probes in a scratch worktree (SQLite, `DJANGO_DEBUG=1`). **There is no Postgres locally. Every Postgres statement below (triggers, TRUNCATE, roles, privileges) was read, not executed.** The 3 skipped tests are the Postgres-only ones, including the NFR-4 privilege test. The scratch worktree is removed. No repo file was changed.

## Verdict (first review at 12c4124): BLOCKED. Superseded by the re-review at the end of this file.

The Python guard and the triggers are good. The blocker is NFR-4 and the S1-10 Done-when line. The repo documents the privilege claim but does not satisfy or verify it for the role the application actually connects with (F1). Three smaller in-scope fixes (F2, F3, F4) are required in the same PR. The rest is assigned to named tasks or to the human.

## Findings

### F1. HIGH, blocks. NFR-4 is proven for a role the test invents, not for the application's role
`backend/tests/test_audit.py:287-333` (`test_restricted_role_cannot_update_or_delete`), `backend/audit/README.md:14-35`.

- The test creates `audit_restricted_test_role`, grants it SELECT and INSERT, switches to it and shows UPDATE, DELETE and TRUNCATE fail with 42501. That only proves Postgres enforces privileges. Nothing in the repo creates, grants or checks the role the application connects with. CI connects as `inventory`, the `POSTGRES_USER` of the postgres image, which is a superuser and owner (`.github/workflows/backend.yml`). On Railway the single provisioned role is also an owner, and in practice a superuser.
- The Done-when says "the app's DB role has no UPDATE or DELETE on the table, proven by a test that tries both and fails". As built, the app role in every environment can UPDATE and DELETE, and only the triggers stop it. Triggers are not the NFR-4 control; NFR-4 is a privilege control.
- A superuser or owner can defeat the shipped triggers with one statement: `ALTER TABLE audit_auditevent DISABLE TRIGGER USER`, `DROP TRIGGER`, `CREATE OR REPLACE FUNCTION audit_auditevent_refuse() ... RETURN NULL`, or `SET session_replication_role = replica` (superuser only, and skips ordinary triggers). The builder discloses the first two. `session_replication_role` and the function replacement are not mentioned. The test itself disables the triggers (line 308) so the privilege failure is isolated, which shows how cheap that is.
- Positive points: the README is honest that option B is a speed bump, and the repo does not claim more than it has. The migration refuses unknown vendors loudly. TRUNCATE is blocked on Postgres, and a BEFORE TRUNCATE statement trigger also fires when the table is truncated by CASCADE from another table.

Required fix (backend-dev, in S1-10):
1. Add a deploy-time and CI-time guard that checks the role the app actually uses, for example a management command and a Django system check (`audit.E00x`, a deploy check) that runs `has_table_privilege(current_user, 'audit_auditevent', 'UPDATE' | 'DELETE' | 'TRUNCATE')` and `pg_trigger` enabled state (`tgenabled = 'O'`), and fails loudly. It must be a hard error when `DJANGO_DEBUG` is off, so production never silently runs with a privileged role. A named, logged opt-out for the single-role interim is acceptable only if the human picks option B or C (below).
2. Add a test of the real thing: against a Postgres where the connecting role is a non-owner with SELECT and INSERT only (infra provides this in the CI service as a second role, owner runs `migrate`, app role runs pytest or a dedicated step). If that cannot land in S1-10, the Done-when line is not met and the PR description must say so explicitly, with the guard from item 1 as the interim proof.
3. Ship the one-off SQL for the owner and app roles (grants on audit table: SELECT, INSERT, USAGE on its sequence; full DML elsewhere; `REVOKE` for PUBLIC) as `docs/runbooks/` content. That is `infra`'s directory: leave a note or open a task for `infra`.

Human-only (not fixable by agents, and not something I can decide):
- Choose option A, B or C from the README. CLAUDE.md rule 9 and the SOW do not pick one. My recommendation is A before any real tenant data (C as written). B on its own does not meet NFR-4.
- Create the second Postgres role and credentials on Railway, set separate `DATABASE_URL` values for `migrate` and for the web and worker services, and run the grant script. Agents may not touch Railway.
- Confirm on the real Railway Postgres whether the provisioned user is a superuser. I could not check. If it is, a revoke on it is meaningless and only the two-role setup helps.

### F2. MEDIUM, fix in S1-10. The "only audit/ constructs events" test is easily evaded, and `save_base` forges rows for any tenant
`backend/tests/test_audit.py:378-406`, `backend/audit/models.py:102-108`.

- Forgery probe (run): inside `tenant_context(A)`, `AuditEvent(tenant_id=B, event_type="forged.x").save_base(force_insert=True)` inserts a row into tenant B's trail. `save_base` skips `AuditEvent.save` and `TenantOwnedModel.save`, so both the tenant check and `force_insert` handling are bypassed. The DB INSERT privilege is, by design, enough to write any row, so this cannot be fully closed in Python, but the two cheap guards are missing.
- Also run: `AuditEvent.objects.filter().create(actor=u, event_type="po.approved", payload=...)` succeeds with no `record_event`, so no event-type validation, no atomic check and no payload check. The AST test only matches `AuditEvent(...)` as a bare Name and `AuditEvent.objects.create|get_or_create|bulk_create`.
- AST evasions that pass the test today: `from audit.models import AuditEvent as AE; AE(...)`, `audit.models.AuditEvent(...)` (attribute call), `AuditEvent.objects.filter().create(...)`, `AuditEvent.objects.all().create`, `AuditEvent._default_manager.create`, `apps.get_model("audit", "AuditEvent")(...)`, `type(ev)(...)` and `ev.__class__(...)`, `AuditEvent.objects.all_tenants().create`, `save_base`, and `connection.cursor()` INSERT. The scan also skips any path containing a directory named `tests` or `migrations` and `.venv`, so production code under `backend/x/tests/` or a migration is never scanned.

Required fix:
1. Override `save_base` (or `_do_insert`) on `AuditEvent` to enforce the same rules as `save()` (tenant equals current tenant, insert only), and override `create` on both audit querysets to refuse unless called from `record_event` (for example a private token passed through `save`, or a module-level context flag checked in `save`).
2. Make construction fail at the source instead of scanning for it: `AuditEvent.save()` raises unless a private context variable set only by `record_event` is active. That closes every Python evasion above in one place, including aliasing and `apps.get_model`.
3. Keep the AST test as a second layer, but widen it (attribute calls, `.create` on any receiver chain ending in `AuditEvent`, `get_model`, aliases) and drop `tests` from the skip set except `backend/tests/`.
4. Document that raw INSERT with the DB privilege is the residual forgery path. The only control is the hash chain, which the README lists as future work. See F8.

### F3. MEDIUM, fix in S1-10. Actor is not validated as a real user; the check accepts any object with a `pk`
`backend/audit/services.py:66-67, 91`.

- Run: a plain class with `pk = user.pk` was accepted as `actor` (`fake actor ok`). Only `getattr(actor, "pk")` is tested. A non-User model instance with `pk=1` would be recorded as user 1. `is_active` and existence are not checked. The FK constraint (deferred) fails only at commit for a missing id.
- The caller chooses the actor freely, so authenticity depends entirely on callers passing `request.user`. That is the accepted model for a service function, but the type confusion is cheap to close.

Required fix: `isinstance(actor, get_user_model())` and `not actor._state.adding`, else `InvalidAuditEvent`. Reject `AnonymousUser` (already rejected through `pk is None`; keep a test). Also bound `correlation_id` to 64 characters and a safe charset, because HTTP-supplied ids will be stored (F6).

### F4. MEDIUM, fix in S1-10. Tests added in the CI-fix commit: judgement, plus one landmine
`backend/tests/test_audit.py:127-131, 257-263, 299`.

- `test_refuses_outside_a_transaction` now patches `connection.in_atomic_block` to `False`. It proves the branch (`services.py:62`) raises before any DB access. It does not prove a real autocommit call is refused. That is acceptable for a one-line check, and the real-atomic path is covered by every passing `record_event` test. Residual: the check cannot verify the event shares an atomic block with the mutation (a different or already-rolled-back savepoint passes). It is documented as the caller's duty. Accept, but see F7.
- `SET CONSTRAINTS ALL IMMEDIATE` in the TRUNCATE and privilege tests is legitimate: without it Postgres refuses TRUNCATE/ALTER with "pending trigger events" (error text would differ), and the TRUNCATE test still matches the trigger message `append-only`. It does not weaken the proof. Protection of UPDATE/DELETE/TRUNCATE by the trigger remains proven on Postgres, in CI only; I could not run it.
- Landmine, caused by the same trigger: any test with `django_db(transaction=True)`, and `manage.py flush` or `sqlflush`, issue TRUNCATE (Postgres) or DELETE (SQLite) on all tables and will now hit the audit trigger. The builder worked around it by not using real autocommit tests. Future tasks that need transactional tests (Celery, `on_commit`, concurrency) will fail on Postgres teardown. Required: record the constraint in the audit README and open a task for `backend-dev` to provide a test-only flush path (for example a fixture that disables the triggers for the test database only, never in runtime code) before the first task needs it.

### F5. LOW. SQLite `INSERT OR REPLACE` bypasses the delete trigger
Run: on SQLite, `INSERT OR REPLACE INTO audit_auditevent (id, ...)` with an existing id silently replaced the row (`REPLACED: [('x.y', {})]`). SQLite fires DELETE triggers on REPLACE only with `recursive_triggers` on. Postgres has no equivalent (`ON CONFLICT DO UPDATE` fires the UPDATE trigger). SQLite is dev and test only, so no production impact. Required: say in the README that the SQLite triggers are a dev aid, and that `PRAGMA recursive_triggers=ON` is needed for them to cover REPLACE (optional hardening via the `connection_created` signal). Not blocking.

### F6. LOW. Payload and field safety
`backend/audit/services.py:47, 68-72, 105-118`.

- `snapshot()` drops only `password`. For the current `User` (fields: email, is_active, is_staff, date_joined, last_login, is_superuser, groups, permissions) nothing else is secret. But MFA secrets, SSO tokens, API keys, recovery codes (S1-xx MFA tasks) will be added to User or new models and would be written to an immutable log that cannot be scrubbed. Denylist by name is the wrong default for an append-only store.
- Required (before the first MFA or SSO task, assign to that task and to S1-12 for the User/Membership snapshots): switch to an allowlist per model (`audit_fields`), or at least a denylist of names matching `password|secret|token|key|otp|totp|recovery|mfa` that raises if a matching field is not explicitly listed. A test should assert that each tenant-owned and auth model declares its audit field set.
- Payload size is unbounded and caller-supplied; add a size cap (for example 64 KiB) that raises `InvalidAuditEvent`.
- PII (email) in an immutable log is a privacy design question: see F9.

### F7. LOW. Contract and ergonomics issues in `record_event`
- `connection.in_atomic_block` checks only the default connection; fine while there is one DB. Add a comment so a second database does not silently skip it.
- No automatic correlation id; callers must wrap work in `correlation_scope` (known gap). Not a security flaw, but traceability across a request is only as good as discipline. Assign: TenantMiddleware or the first DRF view task should open `correlation_scope(request_id)`. Celery task wrapper must do the same; ContextVars are not propagated to workers.
- `AuditNotInTransaction` and every other `AuditError` are never caught inside the package, and `record_event` has no try/except: it fails loudly. Good (rule 3).
- Tenant context is required (`get_current_tenant` raises `TenantContextMissing`), the target's `tenant_id` is compared to the current tenant (`TenantMismatch`, tested), and `tenant` cannot be passed in. A forged tenant through `record_event` is not possible. Good. Gap: targets that are not tenant-owned (`User`, `Membership`, `Tenant`) skip the check, because they have no `tenant_id` (`Membership` has one? it is in TENANT_EXEMPT_MODELS; if it has a `tenant_id` it is checked, if not it is skipped). A user from another tenant can be named as a target. Covered by F10.

### F8. INFO, assign. Hash chain not implemented
The README discusses a per-tenant hash chain as later work. It is the only control that detects a privileged actor, or the raw INSERT path in F2. Not required for S1-10 given NFR-4 wording. Recommend the human record a decision and a backlog task before the first customer. Option choice is the human's.

### F9. INFO, human decision. `on_delete=PROTECT` makes users and tenants undeletable once they have events
`backend/audit/models.py:75-81`, migration 0001.

- Correct for integrity: deleting a Tenant or User never cascades into or nulls audit rows, and a DB-level FK is the backstop. Probe (run): deleting a user whose events live in tenant B from tenant A's context does not trip Django's PROTECT check, because the collector reads through the scoped `_base_manager` and sees only tenant A's events. The delete is then stopped by the database FK (`IntegrityError` at constraint check). So protection holds, but only through the DB constraint, and the Python-level test `test_actor_with_events_cannot_be_deleted` passes partly by a different mechanism (second assertion is `TenantContextMissing`, not protection). Add a cross-tenant variant of that test.
- Product consequence the SOW does not decide: tenant offboarding and user erasure (privacy requests) can never delete users or tenants that have events. Options for the human: keep forever and deactivate (`is_active=False`, recommended, consistent with the existing access model); or pseudonymise the user row (email replaced) while keeping the id, which needs a defined, audited path; or time-limited retention with an owner-role archival procedure. Do not choose in code.

### F10. MEDIUM, assign to S1-12 and a human decision. User and Membership events and global events have nowhere to go
`backend/audit/services.py:74` and `backend/accounts/models.py` (User and Membership are tenant-exempt).

- S1-07 requires audit coverage of User and Membership changes. `record_event` requires a tenant context. Membership changes inside a tenant are fine. User-level changes (password change, `is_active`, `is_superuser`, login, `createsuperuser`, SSO linking) and platform actions (creating a Tenant) happen with no tenant, so `record_event` will raise `TenantContextMissing`. The SOW does not say where global events live (a `tenant` null on AuditEvent, a platform tenant, or a second table). CLAUDE.md rule 9: stop and list options, do not choose. Options to hand to the human: (a) nullable tenant with a separate platform-scoped read path restricted to staff; (b) a reserved "platform" tenant row; (c) write user-level events once per tenant the user is a member of. S1-12 (phase 2) must not start the user-level audit until this is decided.
- `actor` is also not checked as a member of the current tenant (builder gap). Medium for S1-12: when the approve endpoint or membership endpoints call `record_event`, the permission layer must already have verified membership, and S1-12 must add a test that a non-member actor is rejected, or `record_event` should enforce `actor.get_active_membership().tenant_id == tenant.pk` unless the event is explicitly system or platform. Assign to S1-12, with the rule enforced inside `record_event` if the human agrees.

## Checked and OK

| Check | Result |
|---|---|
| `save()` on existing row, `update_fields`, preset pk (`force_insert`) | Refused or DB error. Tested. |
| `delete()`, queryset `update`, `delete`, `bulk_update`, `bulk_create`, `update_or_create` | Refused, including on `all_tenants()` and through `_default_manager` and `_base_manager` (`base_manager_name = "objects"`, both return `AuditQuerySet`). |
| Private `_raw_delete`, raw SQL UPDATE/DELETE | Blocked by DB trigger (run on SQLite; Postgres read only). |
| Postgres triggers | `BEFORE UPDATE OR DELETE ... FOR EACH ROW` and `BEFORE TRUNCATE ... FOR EACH STATEMENT`. Fire for owner and for CASCADE truncation. Bypassable only by superuser/owner (F1). |
| Reverse and forward migration | Reverse drops the triggers, as any migration owner can. Unknown vendor fails loudly. |
| Tenant or User delete cascading into audit rows | No: both FKs `PROTECT`, DB FK backstop (F9). |
| Tenant isolation of reads | `AuditManager.get_queryset` filters by current tenant, raises without context. Both FKs have `related_name="+"`, so no reverse path from `Tenant` or `User`. Probe and tests confirm tenant B never sees tenant A events. `all_tenants()` is refused on related managers and is covered by the existing `BANNED_ATTRS` allowlist test. No admin registration, no endpoint exists yet. |
| Event-type validation | Regex plus 100-char limit, tested. |
| Failure behaviour | No try/except, transaction rolled back with the mutation, tested. |

## Required before re-review (S1-10)
1. F1 items 1 to 3 (guard against the real role, real-role test or an explicit statement that Done-when is partly open, runbook note to `infra`).
2. F2 items 1 to 3 (single enforced construction path, `save_base` guard, wider AST test).
3. F3 (actor type check, correlation id bound).
4. F4 landmine documented and a task opened.

## Assigned elsewhere
- S1-12 (phase 2): F10 membership events, actor-membership check, `record_event` call in the same `atomic` block as each mutation, non-member actor test, cross-tenant harness coverage of any audit read endpoint.
- First MFA or SSO task: F6 allowlist before any secret-bearing field exists.
- First request-handling task: automatic `correlation_scope`.
- `infra`: runbook for two roles and grants, CI second role (F1.3).

## Human only
- Pick NFR-4 option A, B or C. Create the second Railway Postgres role, set separate `DATABASE_URL` values, run the grants, and confirm whether the Railway user is a superuser.
- Decide where user-level and platform events are recorded (F10), and the erasure and offboarding policy (F9).
- Decide on the hash chain and anchoring (F8).


---

# Re-review at c204503

Method: static read of the diff from 12c4124 to c204503, full test suite on SQLite in a scratch worktree (239 passed, 4 skipped; the skips are the Postgres-only tests), and new adversarial probes. **There is no Postgres locally.** The Postgres guard test (`test_guard_passes_as_restricted_role_and_fails_as_superuser`) and the trigger and TRUNCATE tests were read, not run by me. I rely on the builder's report that they passed in CI on Postgres 16 (242 passed). The scratch worktree is removed. No repo file was changed.

## Verdict: APPROVED, with two small conditions (F11, F12) to land in this PR before merge

F1 to F5 are resolved to the standard I set, with the residuals listed below. F11 and F12 are one-line hardening fixes to the new guard; I will check them by reading the diff, no full re-review needed. NFR-4 is fully met only once the human completes the two-role setup (see "Human-only").

## Status of the first-review findings

| Id | Result |
|---|---|
| F1 | Resolved in-repo, with conditions F11, F12 and the infra note below. NFR-4 is now honestly "guard plus a human-created two-role setup". |
| F2 | Resolved. Residual private-API bypasses are LOW (F13). |
| F3 | Resolved. |
| F4 | Accepted (see below). |
| F5 | Resolved. |
| F6 to F10 | Unchanged, still assigned as in the first review. |

## F1: guard on the real role

- **Deploy-time only: is it enough?** Yes, on one condition. `check --deploy` never runs in gunicorn or in `migrate`, so the guard protects nothing unless the start command or a release step runs it with the APP role's `DATABASE_URL` and fails the deploy. That wiring is `infra`'s file (`railway.*`, Dockerfile) and the human's Railway setup: it is not in this PR, and the PR only has a README note. Do not add a startup check in `AppConfig.ready` (a DB query at import time is fragile and runs for `migrate` too). Condition on `infra`: a task to add `python manage.py check --deploy --fail-level ERROR` before the web and worker start commands, and as a release step with the app URL. Until that task is Done, the guard is a tool, not a control. Please make that task explicit in the backlog; I did not find it.
- **Opt-out.** Acceptable as a named, human-only interim for option B or C, because it still emits a loud Warning `audit.W001` and the README says NFR-4 is then not met. It is the human's decision to use it.
- **README honesty.** Yes. The "What is and is not met (read this first)" section states NFR-4 is not met by the repo alone, lists the bypasses a privileged role has (including `session_replication_role` and function replacement), and says CI itself runs as a superuser.
- **Does the guard test prove its claim?** For the logic, yes: as the connecting superuser it must report UPDATE, DELETE and TRUNCATE and return `audit.E001`; as a SELECT/INSERT-only role via `SET ROLE` it must return nothing; with a disabled trigger or `replica` mode it must report them. It ran on Postgres in CI per the builder. It is a `SET ROLE` simulation, not a separate login, which is acceptable for the check's logic. It does not prove the real Railway role, which only a run of `check --deploy` against the real app URL can.
- **Allowlist entry for `audit/checks.py` in `UNSCOPED_ALLOWLIST`.** Justified, not a weakening. The file runs only read-only catalog queries (`has_table_privilege`, `pg_trigger`, `SHOW`) through `connection.cursor()`, which is what the ban exists to flag, and reads no tenant rows. The entry is file-level, so a later cursor call added to that file would pass unreviewed; keep the justification comment and review any change to that file.

### F11 (MEDIUM, required before merge): the setting fails open on any value except "1"
`backend/config/settings.py` (`AUDIT_REQUIRE_RESTRICTED_ROLE = os.environ.get(..., "0" if DEBUG else "1") == "1"`). Run: with DEBUG off, the values `true`, `yes` and `0` all give `False`; only `1` gives `True`. A typo or a natural value such as `true` in production silently turns Error `audit.E001` into a Warning. Fix: accept only `1` and `0` (case-insensitive `true` and `false` if wanted) and raise `ImproperlyConfigured` on anything else, with a test. The opt-out must be an exact, deliberate value.

### F12 (LOW to MEDIUM, required before merge): column-level UPDATE is not detected
`backend/audit/checks.py`, `_postgres_problems`. `has_table_privilege(..., 'UPDATE')` is true only for a table-level grant. A role granted `UPDATE (payload)` passes the guard yet can change audit data (the row trigger would still fire, but then the privilege layer is not the control). Fix: also check `has_any_column_privilege(current_user, 'audit_auditevent', 'UPDATE')` and report it, with a test as the restricted role plus a column grant. Optionally also report membership in a role that can `SET ROLE` to the owner (rare; document it instead if not done).

## F2: forging again

Probes on SQLite, `DJANGO_DEBUG=1`:

- The write gate is closed after a failed `record_event` (`gate open after failure: False`); it is released in `finally`. A new thread does not inherit it (`thread gate [False]`). Gate is open only around `event.save()` inside `record_event`; there is no nested `record_event`, and signals run only in that window.
- `copy.copy(event)` with `pk=None` then `save()` is refused (`AppendOnlyViolation`, because the copied `_state.adding` is False).
- `AuditEvent.objects.create/filter().create`, `save_base()` (bound), `bulk_create`, and aliases are refused at runtime by the gate and by the tests.
- `loaddata` or `serializers.deserialize(...).save()` was blocked in my probe (`TenantContextMissing`), but that is because no tenant was set; the deserializer calls the unbound `Model.save_base(obj, raw=True)`, which bypasses the override. See F13.
- Raw SQL `INSERT` is still allowed by design (INSERT privilege is needed). Only the hash chain detects that (F8).

### F13 (LOW, accept; document and tighten the AST ban)
Run: `models.Model.save_base(event, force_insert=True)` (unbound) and `AuditEvent.objects.all()._insert([obj], fields=..., using="default")` each inserted a forged row into another tenant's trail, bypassing the gate. These need explicit use of Django private APIs and are caught by human review, so they are a tripwire gap, not a runtime hole closable in Python. Also `from audit.context import _allow_write` opens the gate for any caller. Fix (cheap, may be folded into the F11 and F12 commit): add `_insert`, `_do_insert`, `_allow_write`, `_write_allowed` and unbound `Model.save_base` to the AST ban, and note the residual in the README. Not blocking.

The widened AST ban (migrations and nested `tests/` now scanned, only `audit/` and `backend/tests/` skipped, empty allowlist) is a clear improvement. It only inspects files that mention `AuditEvent`, so code that builds the class name dynamically evades it; that is acceptable for a second layer behind the gate.

## F3: actor and correlation id
Resolved. The actor must be an instance of the user model, saved, with a pk; fake objects, `AnonymousUser`, unsaved users and other models are rejected (tested). `correlation_id` matches `^[A-Za-z0-9._:-]{1,64}$`, both when passed and when taken from `correlation_scope` (tested). Actor-is-a-member of the current tenant is still not checked: assigned to S1-12 (F10 stands).

## F4: flush landmine
Acceptable. It is documented in `audit/README.md` and `tests/conftest.py`, and no test-only reset helper is shipped. That is the right call: a helper that disables the triggers is the risk. The suite does not need one yet (239 pass here). Condition: the open `backend-dev` task must be in `docs/backlog.csv` and be a dependency of the first task that needs `django_db(transaction=True)` (Celery, `on_commit`, concurrency tests). The helper must be test-only and must recreate the test database, never disable triggers in runtime code.

## F5: SQLite INSERT OR REPLACE
Resolved. The BEFORE INSERT trigger `audit_auditevent_no_replace` refuses an insert onto an existing id; a test covers it and the guard checks the trigger exists on SQLite. Editing the unmerged migration 0002 is fine because 0002 has never been merged or deployed. Anyone whose local SQLite database already applied the old 0002 must recreate it, or the trigger and the guard will report it missing (loudly).

## Remaining

In-repo, this PR: F11, F12 (conditions). Optional: F13 tightening.

Assigned (unchanged): S1-12 membership events and actor-membership check (F10); MFA/SSO task payload allowlist (F6); first request task correlation scope (F7); `infra` start-command, release step, runbook and second CI role (F1); `backend-dev` flush helper (F4).

## Human-only
- Choose option A, B or C. I recommend A before any real tenant data; B needs `AUDIT_REQUIRE_RESTRICTED_ROLE=0` and leaves NFR-4 unmet.
- Create the second Railway Postgres role and credentials, set separate `DATABASE_URL`s for `migrate` and for web and worker, run the grants (SELECT and INSERT only on `audit_auditevent`, USAGE on its sequence, REVOKE from PUBLIC), and confirm whether the Railway user is a superuser.
- Apply the `infra`-written start-command and release step on Railway, then run `check --deploy` against the real app URL and confirm there is no `audit.E001`. That run is the only proof of NFR-4 for the real role.
- Setting `AUDIT_REQUIRE_RESTRICTED_ROLE=0` in production is the human's explicit opt-out.
- Decide where user-level and platform events are recorded (F10), the erasure and offboarding policy (F9), and the hash chain (F8).
