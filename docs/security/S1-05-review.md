# Security review: S1-05 Tenant model and tenant-scoped data access

- Branch: task/S1-05-tenant-scoping, commit 31b7d89
- Reviewer: security agent. Date: 2026-12-09
- Requirements: FR-A1, NFR-2, CLAUDE.md rules 1-3. Done-when: Tenant model exists; every tenant-owned model uses a manager that requires a tenant in context and raises if none is set; middleware sets the tenant from the authenticated user.
- Method: read the full diff, ran the existing suite (23 passed), and ran adversarial probes from a scratch file outside the repo (nothing in the repo was modified). Probe results are quoted below.

## Verdict: BLOCKED

The base mechanism (manager, ContextVar, middleware cleanup, TenantMismatch on save/delete/bulk) is sound and the stated Done-when is met for the happy path. It is blocked because two bypasses are demonstrated and cheap to close in this task. Without them the guarantee "every tenant-owned model is scoped" is not structurally true. Findings F1 and F2 must be fixed in S1-05. F3 and F4 are cheap and should be fixed here, but may move to S1-06 as named below.

## What holds (verified)

- Scoped manager covers get, filter, exclude, values, values_list, aggregate, count, in_bulk, union, iterator, update, delete (probes: `in_bulk` of another tenant's pk returns `[]`; aggregate counts only own rows; values shows only own rows).
- No tenant in context raises TenantContextMissing for queries and saves. No silent all-tenant fallback.
- `_default_manager` and `_base_manager` are both TenantManager. Forward FK access and prefetch of another tenant's row fail loudly (DoesNotExist / RelatedObjectDoesNotExist). Reverse managers are scoped.
- save/delete/refresh_from_db/bulk_create/bulk_update raise TenantMismatch for a foreign tenant. `update(tenant=...)`, `update(tenant_id=...)`, `save(update_fields=["tenant"])` and `get_or_create(defaults={"tenant": other})` are refused.
- `raw()` on the manager is refused. ContextVar reset is in a `finally`. Middleware clears on exception, hides an outer tenant for anonymous users, and rejects a user object with no `get_active_tenant`. Threads do not inherit the tenant (a fresh thread sees None, so it fails loudly).
- Middleware ordering in settings: after AuthenticationMiddleware, correct.

## Findings

### F1. HIGH. Cross-tenant foreign keys are not validated; joins then leak the other tenant's data (must fix in S1-05)

File: `backend/tenants/models.py:90-119` (`TenantOwnedModel.save`) and `:42-58` (`TenantQuerySet.bulk_create/bulk_update`); builder's known gap "cross-tenant FK assignment not validated".

Demonstrated in tenant A's context, with `wb` a Widget owned by tenant B:

```
Part.objects.create(widget_id=wb.pk, label="x")                       -> saved (xfk_saved True)
Part.objects.select_related("widget").get(pk=p.pk).widget.name        -> "wb"   (LEAK)
Part.objects.filter(pk=p.pk).annotate(n=F("widget__name"))            -> ['wb']  (LEAK)
Part.objects.filter(widget__name="wb").count()                        -> 1       (existence oracle)
```

Joins (select_related, F across relations, `widget__x` lookups) do not go through the manager, so scoping stops at the first table. Any endpoint or serializer that accepts a raw id (an IntegerField, a `widget_id` write, a bulk import row) can create the cross-tenant link, and the next read leaks. The same applies to auto-created M2M through tables (see F2). This is exactly "write another tenant's rows" in effect, and import (Sprint 2) will pass raw ids.

Required fix, in S1-05: in `TenantOwnedModel.save()`, `bulk_create` and `bulk_update`, for every concrete forward FK/OneToOne to a TenantOwnedModel, verify the target belongs to the current tenant. If the related object is cached, compare its `tenant_id`. Otherwise run a scoped existence check (`related_model.objects.filter(pk=value).exists()`, which raises or fails for foreign rows). Raise TenantMismatch. Add tests for: create with foreign `widget_id`, create with foreign `widget=obj`, update of an FK to a foreign id, bulk_create and bulk_update with a foreign FK, and a null FK allowed. A database-level composite FK (tenant_id, id) is an alternative that gives defence in depth; that is a design decision for the human and is not required for this task.

### F2. HIGH. Nothing enforces the invariant on models; a second manager or M2M silently bypasses scoping (must fix in S1-05)

Files: `backend/tenants/models.py:90-107`; no system check exists anywhere. Builder's known gaps "non-TenantOwnedModel models" and "nothing enforcing the base class".

Demonstrated:

```
class Extra(TenantOwnedModel):
    plain = models.Manager()          # declared first
-> Extra._default_manager is plain Manager (unscoped); managers = ['plain', 'objects']

class M2M(TenantOwnedModel):
    w = models.ManyToManyField("testapp.Widget")
-> auto through table has fields ['id','m2m','widget'], no tenant column, no scoping, no validation
```

The first makes `_default_manager` unscoped, which also feeds DRF `queryset` defaults, ModelAdmin and related managers. The second allows cross-tenant links via `.add(pk)`. A future model that forgets the base class is unscoped by default, and Tenant itself is intentionally unscoped, so any endpoint that exposes Tenant needs explicit restriction.

Required fix, in S1-05: register a Django system check (error level, runs under `manage.py check`, and so in CI) that, for every TenantOwnedModel subclass, asserts `_default_manager` and `_base_manager` are TenantManager instances, forbids implicit M2M through tables (require an explicit through model that is itself a TenantOwnedModel), and forbids `unique=True` on non-tenant fields (see F8). Also add an explicit exempt list (a setting such as `TENANT_EXEMPT_MODELS`, containing `tenants.Tenant` and framework models) and make the check fail for any project-app model that is neither a TenantOwnedModel nor on the list. If the human prefers to move the "unlisted model must be classified" part to S1-06, scrum-master must amend the S1-06 row to say so. The manager and M2M checks must stay in S1-05. Add a test that defines offending models and asserts the check errors.

### F3. MEDIUM. The escape hatch `all_tenants()` is unrestricted and unguarded (fix in S1-05; the lint half may move to S1-06)

File: `backend/tenants/models.py:76-82`.

It works with no context, on every model, from any code, and is available on related managers: `wa.parts.all_tenants().count()` returned 2 (ignores the relation filter and returns every tenant's parts). `all_tenants().update(tenant=a)` succeeded (returns 1), so it can re-assign rows between tenants. The docstring tells reviewers to grep, but nothing enforces it.

Required: (a) add a test in S1-05 that greps `backend/` (excluding tests and migrations) for `all_tenants(` and fails unless the file is on a short explicit allowlist, currently empty. (b) Consider making the unscoped queryset refuse `tenant`/`tenant_id` updates. (c) Move the grep to a ruff/CI rule in S1-06 if preferred, but the S1-06 row must name it. Each later use (audit, admin, Celery fan-out) must be justified in its PR.

### F4. MEDIUM. extra(), RawSQL and cursor() bypass scoping (extra: fix in S1-05; the rest to S1-06 lint)

File: `backend/tenants/models.py:42-58`. Builder's known gap.

Demonstrated: `Widget.objects.extra(select={"o": "(select name from testapp_widget where id=<B's pk>)"})` returned `['wb']`. `RawSQL`, `connection.cursor()` and `QuerySet.extra()` all read other tenants' rows. `Manager.raw` is refused, but these are not.

Required: override `extra()` on TenantQuerySet to raise TenantScopingError (a three-line change, in S1-05). For RawSQL and cursor, add a CI rule (ruff `banned-api` or a grep test) forbidding `.extra(`, `RawSQL`, `connection.cursor` and `RawQuerySet` outside an allowlist. This may be assigned to S1-06 (CI wiring); the PR must say so.

### F5. MEDIUM. Tenant is set before DRF authenticates (defer, assigned to S1-07 and S1-06)

File: `backend/tenants/middleware.py:32-44`. Builder's known gap.

Session auth is safe because AuthenticationMiddleware has already resolved the user. For token, JWT or SSO authentication done by DRF authenticators, the middleware sees AnonymousUser, so every query raises TenantContextMissing. That is loud and safe, but it invites a later workaround (setting the context inside an authenticator and never resetting it, which is a leakage risk). Also the middleware does not check `Tenant.is_active` or membership; it trusts `get_active_tenant()`.

Not a leak today. Assign to S1-07 (custom user): `get_active_tenant()` must verify an active Membership and `tenant.is_active`, and the Membership/User lookup must not itself use the scoped manager (the middleware calls it before any tenant is set, so a scoped Membership would raise or recurse). Any DRF-side tenant setting must go through a base APIView that wraps `dispatch` in `tenant_context` (reset in `finally`). S1-06 must include a test with a non-session authenticated request. Add these two lines to the S1-07 task description.

### F6. LOW. ContextVar propagation not tested for async, thread pools and Celery (defer; name S1-10 and the first Celery task)

File: `backend/tests/test_tenant_scoping.py:154-160` (the only concurrency test).

By analysis: ContextVar default None gives a loud failure in new threads and Celery workers (no carry-over). asgiref copies context into `sync_to_async` and restores it, and the middleware's `finally` reset keeps this correct. The middleware is sync-only, which Django adapts. Not verified by tests. A StreamingHttpResponse generator is consumed after the middleware resets the context, so it fails loudly rather than leaking; document it.

Required: add tests for `sync_to_async`/`async_to_sync`, `ThreadPoolExecutor` (no inheritance), and two interleaved asyncio tasks with different tenants. Add a Celery base task requiring an explicit `tenant_id` argument, wrapped in `tenant_context`, when the first Celery task is written (S1-10 or the first import/forecast task; the owning agent must name it in the PR).

### F7. LOW. Tests do not prove several claims in the Done-when and the docstrings

File: `backend/tests/test_tenant_scoping.py`.

- Middleware tests use `FakeUser` and call `TenantMiddleware` directly. None runs through the real middleware stack, so the ordering in settings (after AuthenticationMiddleware) is not asserted. Add an integration test with the Django test Client and a logged-in user, plus a test asserting the index order in `settings.MIDDLEWARE`.
- No test for FK handling (F1), `exclude`, `values`, `in_bulk`, `iterator`, `union`, `select_related`, `prefetch_related`, or the F-expression join. Add them with the F1 fix.
- `TenantOwnedModel` docstring says subclasses "must inherit `TenantOwnedModel.Meta` so `base_manager_name` is kept". In this Django version a subclass with its own un-inherited Meta still got a TenantManager base manager (probe), so the claim is unproven. Either test it or reword; the F2 check makes it moot.

### F8. LOW. Global uniqueness leaks across tenants (guidance for S1-08, enforced by the F2 check)

`unique=True` or a plain primary-key/unique collision lets tenant A detect tenant B's rows (IntegrityError) and block B's data. Primary-key collisions on `update_or_create(pk=<foreign pk>)` also raise IntegrityError instead of a clean not-found (an existence oracle on sequential ids). S1-08 must use `UniqueConstraint(fields=["tenant", ...])`, never bare `unique=True`, on tenant-owned models.

### F9. INFO. Items checked with no finding

- Migrations: `tenants/migrations/0001_initial.py` creates only Tenant; no data operations. The test app has no migrations and is installed only in `settings_test.py`, not production settings. When S1-08 adds the first real tenant-owned model, check that the generated migration state and any RunPython use historical models (plain managers, unscoped) deliberately; I did not test `base_manager_name` serialisation in migrations.
- Admin: no model is registered. When one is, ModelAdmin uses the scoped default manager, so staff need a tenant in context; superusers will need a documented approach. Do not solve it with `all_tenants()` without review.
- Deleting a Tenant is PROTECT and cascades only through the scoped manager; the database foreign key is the backstop.
- `Tenant` is not tenant-owned, so any endpoint that serialises Tenant must be restricted by role (S1-07).

## Required before re-review

1. F1: FK tenant validation in save/bulk_create/bulk_update, with tests.
2. F2: system check for manager, M2M and classification (or an amended S1-06 row for classification), with tests.
3. F3(a) and F4 (`extra()` override): small hardening and a grep test; or the explicit S1-06 assignment in the PR description.
4. F7: integration test through the real middleware stack and tests for each query-method claim.
5. PR description to list the deferrals: F5 to S1-07 and S1-06, F6 to the first Celery task, F8 to S1-08.

Rule 9 flag: an FK-validation approach that adds a DB-level composite constraint (F1 alternative) is a design choice the SOW does not make; the human decides if wanted.

Verification note: I ran the repo tests and probes with `python -m pytest`. The probe files were kept in the session scratchpad and are not part of the repo. No application code was changed.
