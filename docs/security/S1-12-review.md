# Security review: S1-12 phase 1 (tenant-scoped Membership and membership-management guards)

- PR: #10, branch `task/S1-12-membership-management` (head aac3a7c)
- Reviewer: security agent, 2026-12-20
- Scope: phase 1 only. Phase 2 (audit wiring through S1-10 `record_event`) is not in this PR.
- Method: read the full diff and the unchanged code it relies on (`tenants/models.py`, `tenants/middleware.py`, `accounts/permissions.py`, `accounts/roles.py`). Ran the suite in a throwaway worktree of the PR head, then wrote adversarial probes. SQLite only (no local Postgres), `DJANGO_DEBUG=1`. The worktree and probe file were deleted afterwards. Nothing in the repo was modified.
- Results of the run: `pytest` 260 passed (104 s), `manage.py check` clean.

## Verdict for phase 1: BLOCKED

The design is sound and most guards hold. Two bypasses of the write guard are real and were demonstrated, and the name-based ban misses several evasions that I executed against its own detector. Fix F1 to F4 and re-review. F5 to F9 are required but are not blockers. None of this is reachable from production today (see "Fail-closed design"), so the block is about the guarantees S1-12 claims in its Done-when, not about a live hole.

## Findings

Severity scale: High = breaks a stated Done-when guarantee or a project rule; Medium = weakens a guarantee, needs fixing before merge; Low = fix soon; Info = no action or owner decision.

### F1 (High): deleting a User cascades into Membership and skips every guard

- Files: `backend/accounts/models.py:215` (`user = ForeignKey(User, on_delete=CASCADE, ...)`), `models.py:252-254` (the `delete()` guard only covers `Membership.delete()` and `MembershipQuerySet.delete()`).
- Demonstrated: inside `tenant_context(a)`, `User.delete()` on one of two admins removed the membership. Deleting the remaining admin then left the tenant with zero memberships and zero admins. No `service_writes`, no last-admin guard, no self-change guard, no audit call. Django's deletion collector removes the rows with `_raw_delete`, which never calls the overridden `delete()`.
- This breaks the Done-when line "a service layer is the only way to create or change memberships" and rule 5 (every mutation audited). The user-delete path is reachable the moment anyone adds an account-deletion or GDPR-erasure feature. `django.contrib.admin` is not installed today, which is the only reason it is not reachable now.
- A side effect worth knowing: a user belonging to another tenant cannot be deleted in this tenant's context cleanly. The collector sees no membership (scoped base manager), so it deletes the user, and the FK then fails at commit on Postgres (deferred constraint). It fails loudly, but only by accident.
- Required fix: change `Membership.user` to `on_delete=PROTECT` (migration), so deleting a user who has a membership raises `ProtectedError`. Add a service `remove_membership` (actor admin, no self, last-admin guard, audit) as the only way to delete a row. Add a test that `User.delete()` and `User.objects.filter(...).delete()` fail with a membership present, in and out of a tenant context.

### F2 (Medium): the write guard is bypassable through ordinary, unbanned calls

- Files: `backend/accounts/models.py:242-254` and `183-203`.
- Demonstrated on the PR head:
  - `Model.save_base()` is not overridden. `m = Membership.objects.get(...); m.role = "viewer"; m.save_base()` wrote the row with no `service_writes`.
  - `django.db.models.QuerySet(Membership)` is a plain queryset. It listed all 3 memberships across both tenants and `.update(role="viewer")` changed all 3. The guard only exists on `MembershipQuerySet`. `OwnAccessManager.resolve_for` also builds on this plain base queryset (inside `accounts/`, acceptable), but nothing stops other code that holds the model class.
  - Any code holding an instance from the public `request.user.get_active_membership()` reaches the model class through `m._meta.model`, so no banned name is needed (see F4).
- `save()` with `_state.adding` True and an existing pk issues UPDATE-then-INSERT. `Membership(pk=existing, tenant=T, user=other, ...)` inside `service_writes` overwrote the stored row (blocked in my run only by a missing `created_at`; with `created_at` supplied it succeeds). Services never construct instances with a pk, so this is latent. Low on its own.
- Required fix:
  1. Override `save_base()` (and, if feasible, `_raw_delete` and `_update` on a queryset subclass) to call `require_service_write`, and make `save()` use `force_insert=True` when `_state.adding` is true.
  2. Add the DB-level backstop in F9, since Python-level guards cannot be complete.
  3. Tests: `save_base`, `QuerySet(Membership).update/delete`, and `Membership(pk=existing)` all refused.

### F3 (Medium): `_require_admin_actor` trusts a stale `User` object for `is_active`

- File: `backend/accounts/services.py:68-78`.
- The spec says the actor is checked against the database, not arguments. The membership and role are read from the DB, but `actor.is_active` (line 71) and `tenant.is_active` (line 73) come from in-memory objects. Demonstrated: a user set inactive in the DB, passed in as an older object, successfully created a membership.
- A deactivated admin whose request object was loaded before deactivation, or any long-lived caller (Celery task, cached user), keeps full admin power for the lifetime of the object.
- Required fix: re-read both from the DB inside the transaction, for example `User.objects.filter(pk=actor.pk, is_active=True).exists()` and `Tenant.objects.filter(pk=tenant.pk, is_active=True).exists()`. Lock the actor's membership row too (`select_for_update`, see F5) so an actor demoted concurrently cannot finish the action. Add a stale-object test.

### F4 (Medium): the name-based ban is not a robust barrier

- File: `backend/tests/test_membership_ban.py`.
- I ran the PR's own `account_ban_offenders` against nine snippets. All nine returned no offence:
  1. `from accounts.permissions import User` then `User.objects.all()`. The import is skipped because `accounts.permissions` is an allowed module (line 94 and 100 both skip it), and bare `User` is not in `BANNED_NAMES` (only in attrs and import names).
  2. `Foo.objects.filter(user__memberships__role="admin")`. Join lookups through the reverse relation bypass the scoped manager. I confirmed on the PR head that `User.objects.filter(memberships__role="admin")` returns users of both tenants. The ban only matches the exact string `"memberships"`, not a keyword or lookup path containing it.
  3. `qs.prefetch_related("user__memberships")`.
  4. `Foo.objects.values("user__memberships__tenant_id")`.
  5. `m = request.user.get_active_membership(); m.role = "admin"; m.save_base()`.
  6. `QuerySet(m._meta.model).update(role="admin")` (`_meta.model` and `QuerySet` are not banned).
  7. `from .. import accounts` (relative import with `module=None` is not checked).
  8. `importlib.import_module("accounts." + "models")` (the string check is exact-match only).
  9. `getattr(m._meta.model, "own_" + "access")`.
- The 29 listed evasions are caught, but they are the spellings the author thought of. Items 2 to 4 are not exotic: they are normal Django query code and give a cross-tenant read of role and tenant data. Items 5 and 6 are privilege escalation with a handful of ordinary calls.
- Also: `_sources()` skips any path containing a directory named `tests` or `migrations` (line 133), so a production package named `tests` is exempt.
- Required fix (the ban is a tripwire, so make it fail on substrings, not exact names):
  - Flag any string constant, keyword name, or attribute containing `memberships` outside `accounts/`.
  - Flag `User` as a bare `Name`, and imports of any model name from `accounts.permissions`.
  - Flag `_meta` followed by `model`/`concrete_model`/`related_objects`, `save_base`, `QuerySet(`, `import_module`, `importlib`, relative imports that resolve to `accounts`, and `getattr`/`setattr`/`vars` with non-literal arguments.
  - Restrict the directory skip to `tests/` at the backend root and `<app>/migrations/`.
  - Add the nine snippets above to `EVASIONS`.
- State in the file docstring that this is a tripwire against accidents and that F1, F2 and F9 are the structural controls.

### F5 (Medium): last-admin guard is race-safe in outcome but deadlock-prone, and the concurrency test is not concurrent

- File: `backend/accounts/services.py:93-107`, `187-226`; test `backend/tests/test_membership_services.py:405`.
- Reasoning (Postgres, READ COMMITTED, not executed here since no Postgres is available): two admins A and B each demote the other. Each transaction locks its own target first (`_locked_target`), then runs `select_for_update` over all active admins with no `ORDER BY`. T1 holds B and waits for A; T2 holds A and waits for B. Postgres detects the deadlock and aborts one with `OperationalError`. The outcome is safe (the tenant never ends with zero admins) and loud, which is acceptable under rule 3. But the lock order is not deterministic and the failure surfaces as a raw database error.
- The test named `test_concurrent_demotions_leave_one_admin` is sequential and passes on SQLite, which ignores `FOR UPDATE`. `test_admin_rows_are_locked_inside_a_transaction` only spies on the call. Neither proves the race behaviour.
- Required fix: lock the actor row, the target row and the admin set in one query ordered by `pk` before any decision, so lock order is identical across callers. Map `OperationalError` (deadlock, serialization) to a typed retryable error. Rename the test, and add a real two-connection test to run in CI against Postgres (needs `infra`: a Postgres service in the workflow; open a task for it). Until then, record that the race guarantee is argued, not tested.

### F6 (Medium, phase 2): `bootstrap_membership` is an unauthenticated admin-creation path

- File: `backend/accounts/services.py:175-183`.
- With no actor, any caller holding a tenant context can create a membership of any role (including admin) for any user without one. The only barrier is the name ban (test time, bypassable, F4) and, in phase 1, the unwired audit hook. When phase 2 wires the audit, this function becomes live production code.
- Required fix (phase 2, before merge of that PR): restrict it to its documented purpose. For example, refuse unless the current tenant has no active admin, and require `role == admin` in that case. Seeds and tests that need other roles can use a test-only helper. Do not call it from any view or Celery task; if provisioning needs a runtime entry point, make it a management command.

### F7 (Low): `UserAlreadyMemberError` is a membership-existence oracle

- File: `backend/accounts/services.py:150-160`.
- The message is neutral and names no tenant, which is good. But an admin of tenant A who can name a user (by id, and later by email through the future endpoint) learns whether that user is a member of some other tenant. Inherent in the one-tenant-per-user rule (owner decision 2026-12-09). Confirmed in my run: the error text is the same for "member of this tenant" and "member of another tenant".
- Required: no code change now. When the HTTP endpoint is built, it must look the user up in a way that does not distinguish "unknown email" from "already a member elsewhere", or the owner must accept the oracle. Leave a note in the endpoint task.

### F8 (Low): small hardening items

- `User.get_active_membership()` is public and works on any `User` object, so code that can fetch an arbitrary user (User is exempt and unscoped) can resolve that user's tenant and role. Pre-existing and inherent while User is exempt. The ban keeps `User` out of other apps; F4 closes its gaps.
- `create_membership` accepts an inactive target `User` without comment. Decide whether that is intended (invited-but-not-activated flow) and test it.
- Deleting a Tenant from a different tenant's context passes Django's PROTECT check (the scoped base manager hides the rows) and only fails at commit on Postgres. Pre-existing pattern for all tenant-owned models, fails loudly; note for the platform-admin task.

### F9 (Medium, recommended before production): no DB-level immutability or write backstop

- Migration `backend/accounts/migrations/0003_membership_tenant_scoped.py` only changes model state (options and FK flags), no SQL.
- Immutability of `tenant_id` and `user_id` is enforced in `save()`, `update()` and `bulk_update()` only. F1 and F2 show the Python layer can be skipped by raw deletes, `save_base`, plain querysets and raw SQL. A trigger is warranted: a Postgres `BEFORE UPDATE` trigger that raises when `tenant_id` or `user_id` changes (a `RunSQL` guarded by `connection.vendor == "postgresql"`, with a reverse). It is cheap, has no runtime cost worth noting, and makes the most dangerous change (moving a membership to another tenant) impossible however the write arrives. A trigger on DELETE is not recommended, since the removal service must still work. The existing CHECK constraints (valid role, flag only on approver) are good and stay.
- Not a blocker by itself, but add it with the F1/F2 fixes or open a task and list it as a pre-go-live gate. The S1-10 role-level privilege split (no UPDATE/DELETE on audit) is separate and unchanged.

## Answers to the review focus questions

### 1. Structural scoping: sound, with the F1 exception

- The default and base managers are `MembershipManager` (scoped); `base_manager_name = "objects"` is kept and tenants.E001 verifies both. Without a tenant context any scoped query raises `TenantContextMissing` (tested).
- `user.memberships` goes through the default manager: scoped, and fails without context. I confirmed `prefetch_related("memberships")` returns only the current tenant's rows. There is no tenant-side accessor (`related_name="+"`). Forward `m.user`/`m.tenant` are fine.
- `Membership.own_access`: `get_queryset()` raises, the only method is `resolve_for(user)`, returning at most that one user's row. It cannot list, count or filter. It is reachable with another user's object, so it is only as private as access to `Membership` and `User` instances, which the ban is supposed to restrict (F4). It is used in two places, both in `accounts/`: `User._resolve_access` and the `_create` duplicate check (`services.py:150`). The second use is a deliberate widening of "only the access resolver" and is justified by the one-tenant-per-user rule; it is also the F7 oracle.
- Joins from a related model bypass the manager (`user__memberships__...`): demonstrated, see F4. No admin site is installed. Raw SQL is already refused by `TenantManager.raw()` and `extra()` on scoped querysets. Cascade deletion: F1.

### 2. Write guard: correct for its stated paths, bypassable otherwise

- `ContextVar` default False, set in a `with`, always reset in `finally`. Per thread and per asyncio task, so it cannot leak across requests or Celery workers (prefork or threads). Nested use resets correctly through tokens. The flag is open during `target.save()` so a `post_save` signal handler would run with it open; no handler exists today, so no issue.
- Paths covered: `save()`, `delete()`, queryset `update`, `bulk_create`, `bulk_update`, `delete`. `create`, `get_or_create` and `update_or_create` go through `save()` and are covered. Not covered: `save_base`, `_raw_delete`, plain `QuerySet`, cascade, raw SQL (F1, F2, F9).
- Immutability: model (`save`), queryset (`update` and `bulk_update` reject `tenant`, `tenant_id`, `user`, `user_id`) and the inherited `TenantQuerySet` checks are good. No DB-level enforcement (F9).

### 3. Service guards: hold except the stale actor and lock ordering

- Actor must be an active admin of the current tenant, read from the DB through the scoped manager; the actor argument is used only for its pk (F3 for `is_active`). A foreign admin is rejected because the scoped lookup finds nothing (tested in `test_admin_of_a_cannot_act_in_b_context`). A foreign target is "not found", identical to a missing one: no cross-tenant leak.
- Superuser and `is_staff`: no bypass. Confirmed by running a superuser as actor: `ActorNotAdminError`. `role_allows(..., MANAGE_USERS)` is the only gate.
- Self-change is refused in create, role, flag, deactivate and reactivate. Last-admin guard: see F5; note that with the self-change rule and an admin actor, the guard is only reachable through a race, so it is genuinely a defence in depth and must keep being tested on Postgres.
- `can_approve_risky` only on approver: service check plus the DB CHECK constraint `accounts_membership_elevated_only_approver`. Changing a role away from approver while the flag is set is refused (the admin must clear it first).
- Creation race: the unique constraint on `user` wins and is mapped to `UserAlreadyMemberError` inside a savepoint. Good.

### 4. Name-based ban: not robust enough to be a barrier. See F4.

### 5. conftest audit recorder: acceptable, with conditions

- `tests/conftest.py` patches `services._audit` for every test unless the test requests `real_audit_hook`. It cannot mask the safety net in production because it exists only under pytest. It does hide, for every other test, whether `_audit` is correctly called, only to the extent the recorder is checked: the table-driven tests do assert audit payloads (`test_state_changes_and_audit_payloads`), good.
- One test pins the real hook: `test_unwired_audit_hook_fails_loudly_and_rolls_back` asserts `NotImplementedError` and that no membership remains. It passes. Keep it until phase 2, then replace it with a test that the real `record_event` is called inside the transaction and that its failure rolls the change back.
- Phase 2 must delete the fixture. A recorder of type `calls.append` accepts any argument shape, so it would hide a mismatch with the real `record_event` signature; phase 2 tests must use the real audit table.

### 6. tenants/checks.py E003 and `TENANT_GLOBAL_UNIQUE_CONSTRAINTS`: acceptable

- The change (`checks.py:68-71`) skips only `UniqueConstraint`s whose exact name is in a settings list; `field.unique=True` and `unique_together` are still flagged, and the entry lives in `config/settings.py` where a change is visible in review. It is a controlled, narrow weakening.
- `accounts_membership_one_per_user` is justified: it is the DB enforcement of the one-tenant-per-user owner decision (2026-12-09). A per-tenant unique constraint cannot express it. It leaks nothing beyond the F7 oracle. The settings comment gives the justification, as the rule requires. Approved. When a future task allows several tenants per user, this entry and the constraint must be removed together.

### 7. Existing security tests: none weakened

- `test_accounts.py`, `test_roles_matrix.py`, `test_tenant_hardening.py` changed only to build memberships through `tests/membership_helpers.py`. The DB-constraint tests (one per user, invalid role, flag only on approver) still hit the database through `raw_member`, which writes via `service_writes` and so keeps the intended failure (`IntegrityError`).
- The removed S1-07 AST tripwire is replaced by the new ban, which catches more spellings than the old one but not the nine in F4. The old snippet `User.objects.get(pk=1)` is not in the new list; it is still caught indirectly through the import check, except through `accounts.permissions` (F4 item 1).
- `config/settings.py`: `accounts.Membership` correctly removed from `TENANT_EXEMPT_MODELS`; `tenants/checks.py` E001 to E004 now apply to it and pass.

### Builder decisions

- `MANAGE_USERS` also covers setting `can_approve_risky` (S1-07 F3 asked for a distinct action): owner decision needed, not mine to make. Options: (a) keep as is, the flag change has its own audit event `membership.risky_flag_changed`; (b) add `Action.MANAGE_RISKY_APPROVERS` held by admin only; (c) require two admins or an owner role. Risk of (a): one admin can grant risky-approval power. Mitigated today because the admin role has no approve action and the approve endpoint (later) must enforce a different approver than creator. Flag in the PR for the human.
- `bootstrap_membership`: see F6.
- `UserAlreadyMemberError`: see F7. Message is neutral; acceptable.
- `config/settings.py` changes: acceptable, see item 6.

## Fail-closed design (phase 1): sound

- `_audit` raises `NotImplementedError` after the write, inside `@transaction.atomic`. Every public function (`create_membership`, `bootstrap_membership`, `change_role`, `set_can_approve_risky`, `deactivate_membership`, `reactivate_membership`) calls `_emit` last, so the exception rolls back the whole change; `_create` writes inside a savepoint that is also unwound. A caller that catches the error inside its own transaction still gets a rolled-back savepoint (the services use `atomic`, which nests as a savepoint). Verified by the pinned test.
- Nothing in production imports `accounts.services`: it exists only in `accounts/` and `tests/`. No view, task or command references it, and the PR adds no endpoints, as the backlog requires.
- Caveat: fail-closed covers only the services. Until F1 and F2 are fixed, a user-deletion path or `save_base` can still change memberships with no audit. Those are not services and are unaffected by the hook.

## Required before this PR can be re-reviewed

1. F1: `PROTECT` on `Membership.user`, a removal service, tests.
2. F2: guard `save_base` and friends, force insert for new instances, tests.
3. F3: DB re-read of actor and tenant activity, stale-object test.
4. F4: broaden the ban and add the nine snippets.
5. F5: deterministic lock order and rename or replace the concurrency test; open an infra task for a Postgres CI service.
6. F9: add the Postgres trigger or list it as a pre-go-live gate in the PR.

## What must be re-reviewed in phase 2

- Replacement of `_audit` with `record_event`: called in the same transaction as the write; failure raises and rolls back; no `try/except` around it; payload has actor, tenant, target, before and after; event names unchanged.
- Removal of the conftest recorder and the unwired-hook test; the new tests use the real audit table.
- Every service function emits exactly one event, including the new removal service from F1; none emits on a refused change.
- `bootstrap_membership` restrictions (F6).
- That S1-10's audit table still has no UPDATE or DELETE for the application role after the merge.
- The re-run of the ban with the F4 additions, and the Postgres concurrency test (F5).
- No HTTP endpoint is added without an entry in the cross-tenant harness (rule 2).
