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

---

# Re-review (2026-12-20), head 9124c84

- Scope: fixes for F1 to F6 and F9 plus the new test-only MD5 password hasher.
- Method: diff of 9124c84 against aac3a7c, then a fresh scratch worktree of the PR head. Suite: 301 passed, `manage.py check` clean. Adversarial probes on SQLite (no local Postgres). The Postgres behaviour (lock order, deadlock mapping, trigger) is judged by reading; CI on Postgres 16 is reported green by backend-dev, which I did not verify. Worktree and probe file deleted afterwards.

## Verdict for phase 1: APPROVED, with conditions (none blocks the merge of phase 1)

F1, F2 (as far as Python can go), F3, F4 (join paths), F5, F6 and F9 are fixed. Remaining items are residual risks in the name ban and plain `QuerySet`, listed as R1 to R4 and carried into the phase 2 checklist. Because nothing can call the services in production before phase 2 (`_audit` still raises `NotImplementedError`), no live exposure remains.

## Status of the first-round findings

| Finding | Status | Evidence |
|---|---|---|
| F1 High, user delete cascades | Fixed | `Membership.user` is `PROTECT`, `related_name="+"` (migration 0004). `User.delete()` and `UserQuerySet.delete()` call `_refuse_if_member`, which uses the unscoped `own_access` so it works in any or no tenant context. Probes: `user.delete()` with and without a tenant context, and `User.objects.filter().delete()`, all raise `UserHasMembershipError`. `User qs _raw_delete` is stopped by the DB foreign key (`IntegrityError`). Tenant delete: no context raises `TenantContextMissing`; from another tenant's context the foreign key fails (`IntegrityError`); Tenant has no cascade to Membership. `remove_membership` is the only removal path (admin actor, no self-removal, last-admin guard, `membership.removed` event). |
| F2 Medium, write guard bypasses | Fixed except plain `QuerySet` | `save_base()` is guarded (probe: `MembershipWriteForbidden`); new instances are forced to INSERT in `save()` and `save_base()` refuses a non-forced new instance. `Membership.objects.filter().delete()` is refused. See R1 for the plain queryset. |
| F3 Medium, stale actor | Fixed | `_lock` re-reads user and tenant `is_active` from the DB, then locks the actor row with the others and checks it is an active admin. |
| F4 Medium, ban and joins | Fixed for the nine snippets, partly | See "F4 re-check" and R2. |
| F5 Medium, lock order | Fixed by design, race test still open | See "F5 reasoning". |
| F6 Medium, bootstrap | Fixed | See "F6". |
| F9 Medium, DB backstop | Fixed for tenant_id and user_id | See "F9". |

## F1: other routes to delete a membership

Tried and blocked: `User.delete`, user queryset delete, user `_raw_delete` (DB FK), `Tenant.delete` in no or foreign context (no cascade, FK), `Membership.delete()` and `Membership.objects.filter().delete()` (guard). The collector can no longer remove memberships because the PROTECT check is replaced by the explicit `_refuse_if_member` check and the DB foreign key (`NO ACTION`), which also covers the race where a membership is created between the check and the delete.

Still possible: `QuerySet(Membership).filter(...).delete()` removed a membership in my probe with no guard (see R1). Raw SQL `DELETE` is possible by definition and there is no DELETE trigger.

## F2: judgment on the plain `QuerySet(Membership)`

Confirmed unblockable in Python. A plain `QuerySet` (also reachable as `type(m).objects._queryset_class(type(m))`, which I ran) can read all tenants' rows, update `role`, `is_active` and `can_approve_risky`, and delete rows. Only `tenant_id` and `user_id` changes are stopped at the DB (trigger probe: `IntegrityError`, also for raw SQL). Accepted for phase 1 on these grounds: the attacker must already be running code inside the backend and must name the model class; the ban and PR review are the controls for that; the severity-critical immutability is DB-enforced. R1 asks for a cheap extra and a pre-go-live decision.

## F4 re-check: no cross-tenant join path left

Probes, all blocked with `FieldError` or `AttributeError`: `User.objects.filter(memberships__role=...)`, `User.objects.values("memberships__role")`, `prefetch_related("memberships")`, `Tenant.objects.filter(membership__role=...)`, `Tenant.objects.values("membership")`, `membership_set`. `Tenant` has no reverse accessor (`related_name="+"` on `tenant`). Forward joins from Membership (`select_related("tenant")`, `user`) are inside the scoped manager and only reach rows of the current tenant. No admin site is installed (`django.contrib.admin` is not in `INSTALLED_APPS`), so it is not a path today; if it is added, `Membership` must get a read-only `ModelAdmin` using the scoped manager.

The extended ban (49 snippets, directory skip limited to `backend/tests` and `<app>/migrations`) now catches all nine of my first-round evasions (executed). New evasions I executed that it does not catch:

1. `m = request.user.get_active_membership(); C = type(m); C.objects._queryset_class(C).update(role="admin")`. `type(m)` is flagged only when its argument name contains `user`, `request`, `membership` or `actor`; `m` does not. `_queryset_class`, `.model` on a queryset and `__reduce__` are not banned.
2. `import_string("acco" + "unts.models.Memb" + "ership")` and `sys.modules["accounts." + "models"]` (string checks need the whole literal).
3. `inspect.getmodule(m)`.

R2: flag every single-argument `type(...)` call, `_queryset_class`, `import_string`, `sys`/`inspect`/`gc` imports and `.model` on non-`self` objects outside `accounts/`. Also add `remove_membership` to `ALLOWED_SERVICE_NAMES`, otherwise the future endpoint cannot import the one removal service without editing the ban. The docstring already admits it is a tripwire; the structural controls are the ones that count.

## F5 reasoning (Postgres, not executed)

- One `SELECT ... FOR UPDATE ... ORDER BY pk` selects the actor row, the target row and all active admins of the tenant. Postgres locks rows as it emits them, in sort order; since `pk` is never updated, the out-of-order caveat for `ORDER BY` with `FOR UPDATE` does not apply. Every transaction therefore takes locks in ascending pk, and two admin-changing transactions always share at least the admin set, so they serialise on the lowest common row. No lock-order cycle between two such transactions.
- Two admins demoting each other (A demotes B, B demotes A): the second blocks on the first common row; after the first commits, READ COMMITTED re-reads the updated rows. The second transaction now sees its own actor row as non-admin and fails with `ActorNotAdminError`. If the actor row stays admin but the target was changed, `NoChangeError` or `LastAdminError` follows. The tenant cannot end up with zero active admins through concurrent demotion or deactivation. Removal and deactivation use the same lock set.
- `bootstrap_membership` locks the tenant row, which other services do not. That is safe: bootstrap only runs for a tenant with no active admin, and every other service needs an active admin actor, so they cannot overlap.
- Deadlock (40P01) and serialization failure (40001) are mapped to `MembershipConflictError` through `exc.__cause__.sqlstate`. The driver is `psycopg[binary]` 3.x, which exposes `sqlstate`, so the attribute is correct. The mapping is unit-tested with a fake cause only.
- Residual (R3, Low): the user and tenant `is_active` re-reads are not locked, so a deactivation committed in the same few milliseconds is not seen. Also, `MembershipConflictError` says "retry" but a retry inside the caller's outer transaction fails, because Postgres aborts the whole transaction on a deadlock. The service must be called outside an outer `atomic` (the project has no `ATOMIC_REQUESTS`); document it.
- A real two-connection Postgres test remains an open task. Judgment: acceptable for phase 1 and for phase 2 merge, because the guarantee follows from lock ordering and is supported by CI on Postgres for the single-connection paths. It must be done before the first HTTP endpoint is exposed (a gate on the endpoint task, not on this PR). The test-only database reset it needs should be limited to the test database.

## F6: bootstrap

Refuses a non-admin role, refuses when the tenant has an active admin (probe: with an active admin the call is refused; in my probe the target user already had a membership, so `UserAlreadyMemberError` fired first, and the unit tests cover the `BootstrapNotAllowedError` branch), locks the tenant row, audits with a null actor. Accepted. Note R4 below.

## F9: trigger migration 0005

Postgres `BEFORE UPDATE ... FOR EACH ROW` raising `integrity_constraint_violation` when `tenant_id` or `user_id` differs, and a SQLite equivalent, vendor-checked and reversible; other vendors raise `NotImplementedError`. Probes: raw SQL `UPDATE ... SET tenant_id` and a plain-queryset update of `tenant_id` both raised `IntegrityError`. Notes: on SQLite a later table rebuild drops the trigger (the migration says so); on Postgres the trigger can be dropped by the table owner, so the S1-10 split between the migration role and the application role should keep the application role from owning the table in production (infra to confirm).

## Test-only password hasher

`PASSWORD_HASHERS = [MD5PasswordHasher]` is only in `backend/config/settings_test.py`. `settings.py` does not set it. `wsgi.py`, `celery.py` and `manage.py` default to `config.settings`, and the only reference to `config.settings_test` is the pytest section of `pyproject.toml`; no Dockerfile, compose file or workflow selects it. It cannot reach production unless someone sets `DJANGO_SETTINGS_MODULE` to it by hand. Hardening suggestion (Info): refuse to import `settings_test` when `RAILWAY_ENVIRONMENT` or similar production markers are present.

## Remaining builder decisions

- `MANAGE_USERS` covering `can_approve_risky`: left as is pending the owner. Still an owner decision (options in the first review). Not a blocker, but must be decided before the membership endpoint ships.
- Existence oracle in `UserAlreadyMemberError`: unchanged and acceptable (F7); the endpoint task must unify its response for "unknown user" and "already a member elsewhere".
- Bootstrap entry point: acceptable. A runtime entry point should be a management command and must be listed in `docs/runbooks` by `infra`.
- `config/settings.py`: unchanged since the first review (`TENANT_EXEMPT_MODELS`, `TENANT_GLOBAL_UNIQUE_CONSTRAINTS`); still acceptable.
- Existing security tests: not weakened. The helper `member()` now writes straight to the table for any role, which is test-only (the `tests` directory is outside the ban's scope and is not production code); the removed tests are the ones tied to the old `bootstrap_membership` signature and the lock spy, replaced by new ones.

## Residual risks carried forward

- R1 (Medium, pre-go-live): plain `QuerySet`/`_queryset_class` can read all tenants' memberships and change `role`, `is_active`, `can_approve_risky` or delete rows. Options for the owning agent: (a) make `MembershipManager._queryset_class` return the guarded `MembershipQuerySet` so the `type(m)` route is guarded; (b) add a Postgres trigger on role, flag and delete that requires a transaction-local setting only the services set (`SET LOCAL`), which makes the service-only rule DB-enforced. Choose (a) now, decide (b) before go-live.
- R2 (Low): ban gaps listed in the F4 re-check; add `remove_membership` to the allowed names.
- R3 (Low): unlocked user and tenant activity re-reads; document that services run outside an outer transaction.
- R4 (Low): `bootstrap_membership` also works for a tenant whose only admins are inactive. Confirm this is the intended recovery behaviour.

## Phase 2 checklist (updated)

1. Replace `_audit` with the S1-10 `record_event`, called in the same transaction as the write, with no `try/except`; payload carries actor, tenant, target, before, after. Delete the conftest recorder and the unwired-hook test; use the real audit table in tests.
2. Exactly one event per successful service call, none on refusal, including `membership.removed` (after is `{}`) and `membership.bootstrapped` (actor null).
3. The audit table has no UPDATE or DELETE for the application role after the merge (S1-10).
4. Re-run the ban with R2 changes, and decide R1 (a) now and (b) before go-live.
5. A real two-connection Postgres test for concurrent demotion, deactivation and removal of admins; this gates the first endpoint, not this PR.
6. Every future endpoint on these services must be in the cross-tenant harness and must map `MembershipConflictError` to a retryable response.
7. Owner decision on `MANAGE_USERS` versus a distinct action for `can_approve_risky`.
