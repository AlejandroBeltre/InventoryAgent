# S2-18 security review: bootstrap_membership management command

PR #20, branch `task/S2-18-bootstrap-command` (reviewed at origin head, diff against origin/main 641c4bd). Reviewer: security agent. Scope: CLAUDE.md rules 1, 2, 3, 5; open items from S1-12 and S2-15.

## Verdict: APPROVED, with two required follow-ups that do not need to block the merge (F1, F2) and human-only items

No way to create an admin in an administered tenant, attach a user who belongs elsewhere, or leave tenant context behind was found. The command works with the restricted S2-12 role. F1 and F2 should be fixed in this PR if cheap, otherwise opened as tasks before S2-01 lands (S2-01 adds the first web views, which is when the call_command gap becomes reachable).

## What I ran

- Throwaway postgres:16-alpine (port 55466, removed afterwards), owner role migrated, S2-12 `db-create-app-role.sql` and `db-grants.sql` applied, then the command run as `inventory_app` (no UPDATE/DELETE on audit). Results:
  - Success: one membership, one `membership.bootstrapped` event, `actor_id` null, payload has only role/flag/active values and `target_user_id` (no email, no credential). Output has ids only.
  - Refusals, all exit 1 with `CommandError` and nothing written: `tenant_ambiguous` (slug "1" of tenant 3 vs id 1), `user_inactive`, `user_already_member` (another tenant), `tenant_administered`, unknown tenant (also a 23-digit id: clean `tenant_not_found`, no overflow error), unknown user.
  - Superuser (`root@x.com`) can be bootstrapped (dry run). Case-insensitive email, surrounding whitespace, and `0001` as an id all resolve to tenant 1 (see F5).
  - Race: two processes bootstrapping two different users into the same empty tenant at once: exactly one admin created, the other refused with `tenant_administered`.
  - Dry run: nothing written, but the Postgres sequences advanced (see F4).
  - Tenant context: the test asserts `Membership.objects.count()` raises `TenantContextMissing` after a run; the code uses `with tenant_context(...)` blocks only.
- Mutation tests on the command file in a scratch worktree (file restored after each): see F2.
- SQLite and Postgres suites for the two new/changed test files: 113 passed.

## Findings

### F1. MEDIUM (defence in depth). A web view can still reach the command by obfuscating the command name
`backend/tests/test_membership_ban.py` (substring ban on `membership`, around `_SUBSTRINGS`), new runtime entry point at `backend/accounts/management/commands/bootstrap_membership.py`.
The S1-12 and S2-15 ban stops code outside `accounts/` from naming the service or the string `membership`. Before S2-18 there was no runtime entry point to reach; now there is. I tested a non-allowlisted file (`core/views.py`):

- `call_command("bootstrap_membership")` is caught (string hit).
- `call_command("bootstrap_" + "member" + "ship", tenant="a", email="b")` produces NO offender. Same with `import django.core.management as m; m.call_command(...)`.

Impact: a future view that calls this would let a request promote any unattached existing user to admin of any adminless tenant, bypassing approval of who the first admin is. It needs a code change that passes review, so this is defence in depth, not an exploitable bug today.
Required fix (ban test, `backend` owner): add `call_command`, `execute_from_command_line`, `ManagementUtility` and `django.core.management` imports to the banned names/modules for every file outside `accounts/` and a small allowlist (`manage.py`, `config/`, tests). Also ban any module under `management.commands` being imported. Add a test with the obfuscated form above.

### F2. LOW. The allowlisted command file is guarded only by the AST test, which can be bypassed with `django.apps`
`backend/tests/test_bootstrap_command.py` `test_command_file_only_calls_the_service_function`; `backend/tests/test_membership_ban.py` `FILE_ALLOWLIST`.
Allowlisted files skip the main scan entirely. For the new file the only checks are (a) imports from `accounts*` equal exactly two names, (b) top-level import modules within `{__future__, typing, accounts, django}`, (c) forbidden names/attributes `objects, all_tenants, tenant_context, get_user_model, transaction`, and (d) the "no `embership` in any ban-scan hit" test.
Mutations I tried on the command file:

| Added to the file | Result |
|---|---|
| `from accounts.models import Membership` | both tests fail (good) |
| `from accounts.services import create_membership` | AST test fails (good) |
| `from accounts.services import bootstrap_membership` | both fail (good) |
| `from accounts.models import User as U; U.objects.all()` | AST test fails (good) |
| `from django.apps import apps; apps.get_model("accounts", "Mem" + "bership")` | NO test fails (gap) |
| `from django.contrib.auth import get_user_model` (import only, unused) | no test fails (harmless unless used; using it hits the forbidden name) |

So the claim "cannot name Membership/get_user_model/objects" holds for direct use, not for `django.apps.get_model` with a split string.
Required fix: in the AST test restrict the `django` imports to `django.core.management.base` (exactly `BaseCommand, CommandError, CommandParser`) and reject any `getattr`/`get_model`/`import_module` call. Cheap, and it makes "only parses args, calls one function, prints" true by test.

### F3. LOW. The changed ban test is not weakened, but it is now the only name check on this file
`backend/tests/test_membership_ban.py:419-426`. The old filter `"embership" in h` could never pass for this file because every hit starts with the path `accounts/management/commands/bootstrap_membership.py`. The new filter `"embership" in h.removeprefix(rel)` strips exactly the path prefix; hit strings are `f"{rel}:{line} ..."` (verified at every `found.append`), so only the file's own name is removed and any identifier, attribute, keyword or string containing `embership` still fails (confirmed by mutation M1 and `bootstrap_membership` import, M6). The other exclusion (`accounts_membership_one_per_user`) is unchanged. Nothing else in the file was loosened (allowlist gains exactly one entry, everything else in the diff is the filter). Accepted. Note the consequence: this test says nothing about `User`, `get_user_model` or `objects`; those depend on the AST test, hence F2.

### F4. LOW. Dry run (and every refusal that reaches the insert) consumes Postgres sequence values; audit ids are no longer contiguous
`backend/accounts/services.py` `bootstrap_first_admin`, dry-run branch.
Observed after 3 dry runs, 2 refusals and 2 real runs: audit event ids 6 and 8, membership ids 6 and 8. Rolling back does not return sequence values, so the dry run is not a no-trace operation at the sequence level, and "the audit event id read back" is not a count of events. Nothing in the repo verifies id continuity (grep of the audit README and S2-17 review), so this is harmless today, but it matters for any future "no gaps in the audit log" integrity claim.
Required fix: document it in the runbook and the command help ("ids may skip numbers"). No code change. If gap-free ids are ever promised, that is a design decision for the human, not this task.

### F5. LOW. Tenant resolution details
`backend/accounts/services.py` `_find_tenant`.
- Slug-versus-id ambiguity is refused correctly (tested live). Slug wins only if no tenant has that id; the id wins when no slug matches. A slug that is all digits and equals no id resolves by slug, so an operator typing a number meaning an id could hit a tenant whose slug is that number. The ambiguity check covers the case where both exist; the single-match case is by definition unambiguous. Accepted. Suggest the command print the resolved slug and id before writing, which it already does (after the fact); with `--dry-run` first this is adequate and the runbook should say "always dry-run first".
- Leading zeros: `--tenant 0001` resolves to id 1. Harmless.
- Crafted slug: `Tenant.objects.filter(slug=ref)` is parameterised; no injection. Slug is normalised? Not stripped of case; exact match only.

### F6. LOW. Checks done outside the lock (TOCTOU) for tenant and user activity
`backend/accounts/services.py` `bootstrap_first_admin`: `tenant.is_active` and `user.is_active` are read before `bootstrap_membership` locks the tenant row, and the underlying service re-checks neither. A tenant or user deactivated in the instant between the check and the write would still get the membership. Operator-only, window of milliseconds, and no privilege is gained (an inactive user cannot log in; an inactive tenant is refused elsewhere). Optional fix: re-read both inside the transaction after the `select_for_update` on the tenant. Record only.

### F7. LOW. Audit event read-back after commit can fail after the write has committed
`backend/accounts/services.py` `bootstrap_first_admin`, final `AuditEvent.objects.get(...)`. The membership and event are committed by `_service` before the read-back. If the read raised (for example `DoesNotExist` or a DB error) the operator would see a traceback and a non-zero exit while the admin exists. The lookup key (event type, `target_model`, `target_id` = new membership pk) is unique today because pks are never reused and a new membership has exactly one creation event, and the read ran fine under the restricted role. Required fix (small): catch the exception, print "membership N created; audit event lookup failed, verify manually", and exit non-zero. Alternatively have `record_event` return the event and use it (cleaner; `audit` owner).

### F8. INFO. Recovery of a tenant with only inactive admins is allowed (owner decision)
Confirmed by reading `bootstrap_membership` (active-admin check) and by the S1-12 R4 test. A second, active admin is created; the inactive admin can later be reactivated by that admin. No escalation: the new admin is created by an operator with shell and DB credentials, the event is audited with a null actor. Accepted per the owner decision.

### F9. INFO. Who can run it, and what the audit trail does not record
It is a CLI: whoever has a shell and the app's `DATABASE_URL` can already do anything the app role may do (INSERT audit rows included), so the command adds convenience and an audit record, not a new power. The help text says the actor is null ("system action") and that it never creates users or prints credentials, which is honest. What is missing: nothing records WHICH operator ran it (the null actor is the whole trail). Also a superuser or staff user can be made tenant admin; tenant admin does not confer Django admin access (no Django admin in the MVP per the owner decision). Human decision: whether operator identity should be captured (for example the OS user or a required `--reason` text in the payload). Not required for this task.

### F10. INFO. Error messages: existence oracle is acceptable
`user_already_member` reveals "this tenant" versus "another tenant", `user_not_found` reveals nothing beyond existence, and `tenant_ambiguous` reveals two tenant ids. All are shown only to a shell operator who can query the database anyway, and no message is reachable over HTTP. Accepted. The messages never include credentials or the email address (user id only).

### F11. INFO. i18n and rule 7
Rule 7 lists screens, emails, PDFs and error messages for users. These are operator-facing CLI messages, not shown in the product UI to end users. English-only is acceptable if the human confirms that an operator console is out of scope for rule 7. The labels are built in `BootstrapReport.lines()` and `BootstrapRefused` messages are inline strings, so it would be cheap to translate later. Human decision (the SOW does not state it): confirm English-only for management commands.

### F12. INFO. Runbook missing
S1-12 review asked for an `infra` runbook entry (who may run it, on which environment, how to verify the null-actor audit event afterwards) before this ships. The PR contains no file under `docs/runbooks/`. Not a code finding, so it does not block the merge, but it must exist before the human runs it in production. Owner: `infra` (`docs/runbooks/bootstrap-first-admin.md`): run `--dry-run` first, who runs it, check the event with `event_type = 'membership.bootstrapped'`, sequence gaps (F4), and the fact that the user must already exist.

## Answers to the review questions

1. Escalation: not possible against an administered tenant (service locks the tenant row; the race test with two processes allowed one winner). Attach a user who belongs elsewhere: refused (`user_already_member`; DB unique constraint also guards the race). Superuser: allowed, no extra power inside the product. Wrong tenant through slug/id: refused as ambiguous. Crafted slug: parameterised query. Tenant context is always exited; the guards and triggers are not bypassed (the write goes through `service_writes` inside the service) and it works with the S2-12 restricted role.
2. Audit and rollback: event id read back after commit works (F7 covers the failure mode). Null actor confirmed in the table. Dry-run rolls back membership and event, not sequences (F4). Outer-transaction deadlock: the dry-run runs inside `atomic`, so the service reports "outer transaction is aborted"; the command maps it to `BootstrapRefused("conflict")` and the surrounding `atomic` exits by exception, which rolls back. Correct.
3. Access: shell plus DB credentials (F9). Web reach: not today; F1 for the obfuscated `call_command`.
4. Ban test: F2 and F3.
5. Messages: F10, accepted.
6. i18n: F11.

## Required fixes before merge or as tasks

- F1 (ban `call_command` and friends outside an allowlist) and F2 (pin django imports and dynamic lookups in the command-file test): backend owner, same PR if small, otherwise a task before S2-01 merges.
- F7 (graceful read-back failure): backend owner, optional but recommended.

## Human-only items

- F11 whether English CLI output satisfies rule 7.
- F9 whether to record the operator identity or a reason in the audit payload.
- How the first user is created: owner decision recorded (2026-12-20): a separate audited `create_user` command in the S2-01 PR reading the password from stdin, no Django admin, no signup flow in the MVP. Inactive users are refused by this command (good, consistent with that decision); the underlying service still does not check activity, which is safe only while the ban keeps other callers out.
- Running it against production and the order of operations (create user, dry run, run).

## Assigned to later tasks

- S2-01: `create_user` command with audit and stdin password; the first web views (F1 must be in place before them).
- infra: runbook (F12) including sequence-gap note (F4).
- Any future gap-free audit id promise (F4).
