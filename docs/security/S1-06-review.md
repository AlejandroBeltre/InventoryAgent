# Security review: S1-06 cross-tenant test harness (PR #9)

Branch `task/S1-06-cross-tenant-harness` at cb502f5. Reviewer: security agent. Scope: `backend/tests/**` only (14 new files, no production file touched, no existing test modified).

## Verdict: BLOCKED (fixable in a small follow-up commit)

The harness is well built and catches the main case it was designed for. But two holes let a leaking route pass CI today (F1, F2), and several detection gaps are real (F3 to F6). F1 and F2 are cheap to fix and must be fixed before the harness is trusted as the Rule 2 gate for S2-xx endpoints. Nothing in production code is affected by this PR.

## How this was verified

- Fresh scratch worktree of the branch, repo venv, `DJANGO_DEBUG=1`, SQLite only. There is no Postgres locally, so Postgres-specific behaviour (the audit role grants, RLS-style checks) was not exercised here.
- Full backend suite on the branch: 208 passed, 1 skipped (the empty production scenario parametrisation).
- Probe tests (kept out of the repo, worktree removed afterwards) that added real routes and views and ran the harness against them. Results are quoted per finding.

## Findings

| # | Severity | Finding | Where |
|---|---|---|---|
| F1 | High | Name collision: a route reusing an allowlisted or registered name escapes coverage | `tests/harness/registry.py:111-125` |
| F2 | High | Production gate enumerates a hard-coded `"config.urls"`, not `settings.ROOT_URLCONF` | `tests/test_cross_tenant_endpoints.py:12` |
| F3 | Medium | Create check can pass vacuously (400 is an accepted outcome, no own-tenant positive control) | `tests/harness/scenarios.py:29,164-179` |
| F4 | Medium | Leak detection is body-substring only: headers, counts, ids and non-ASCII escapes are missed | `tests/harness/scenarios.py:71-98` |
| F5 | Medium | No query-parameter, pagination, tenant-selector, multi-membership or inactive-membership scenarios | `tests/harness/scenarios.py:222-254` |
| F6 | Medium | Write and delete meta-tests are satisfied by the model guard (`TenantMismatch`), so the before/after snapshot path is never proven | `tests/test_harness_meta.py:94-105` |
| F7 | Low | Meta-tests accept any `AssertionError` (can pass for the wrong reason) | `tests/test_harness_meta.py:90,104,116,132` |
| F8 | Low | F6 AST ban misses `getattr` strings, `permission_required`, `PermissionRequiredMixin`, `is_superuser` branching and `django.contrib.admin` | `tests/test_auth_hardening.py:240-269` |
| F9 | Low | `production_sources()` skips any path with a part named `tests`, `venv`, `.venv` or `migrations`; scans `backend/` only | `tests/harness/sources.py:9-17` |
| F10 | Info | Routes not served by the resolver are invisible to enumeration (middleware, ASGI mounts, `request.urlconf`, runtime-added patterns) | `tests/harness/routes.py` |

### F1 (High): name collision defeats the coverage rule

`find_coverage_problems` decides coverage by `route.name in registry.names` or by `allowlist.matches(route)` (route string or name). It never checks that a name maps to exactly one pattern, apart from the DRF format-suffix variants that legitimately share a name.

Probe 1 (allowlist): appended `path("leak/", leak_view, name="health")` to `config.urls`, where `leak_view` returns `Widget.objects.all_tenants()` names. `find_coverage_problems` returned `[]`. The gate passes and the leaking route ships.

Probe 2 (registry): appended a route `leak/` named `widget-list` to the enumerated routes with `widget-list` registered. No problem reported for `leak/`. The scenarios only ever `reverse()` the name, which resolves to one pattern, so the second pattern is never called.

Required fix:
1. In `find_coverage_problems`, group routes by full name. For each name, require that every pattern of that name resolves to the same view callback class (compare `callback.cls` / `callback.view_class` / `callback.__wrapped__`, or `callback` identity) and differs only by the `format` suffix. Fail otherwise.
2. Make the allowlist key exact and typed: allow by `(name)` or by `(route)` explicitly (two methods), and fail if an allowlisted name matches more than one distinct callback. Additionally pin the allowlisted callback: `allow("health", reason, view=core.health.health)` and compare `route.callback`, so a different view under the same name no longer matches.
3. Add meta-tests for both probes above (they must fail the enumeration).

### F2 (High): the production gate does not follow ROOT_URLCONF

`test_every_routed_url_is_registered_or_allowlisted` calls `enumerate_routes("config.urls")`. If the project later points `ROOT_URLCONF` at another module (`config.urls_api`, an i18n wrapper, a split public/internal conf), the gate keeps checking the old module and every route in the new one escapes. Probe 4 confirmed that with `settings.ROOT_URLCONF` swapped the function still enumerates only `config.urls` (`['health']`).

Required fix: enumerate `settings.ROOT_URLCONF`, and add a test that asserts `settings.ROOT_URLCONF == "config.urls"` is not hard-coded anywhere else (or simply use the setting). Also assert that no middleware in `settings.MIDDLEWARE` sets `request.urlconf` (grep the production sources for `urlconf` and fail on any hit) and that `settings.ROOT_URLCONF` is the only conf.

### F3 (Medium): create attempts can pass without testing anything

`CREATE_OK = {201, 400, 403, 404, 405}`. `assert_cannot_create_in_other_tenant` merges `{"tenant": id, "tenant_id": id}` into the payload. If the endpoint's `payload` is missing or invalid, the view answers 400 and the check passes. Probe 5: an endpoint registered with the default payload `{}` passed the create scenario. There is also no own-tenant create positive control, so a registration with a bad payload silently turns the create test into a no-op for that endpoint. The same vacuity applies to PUT/PATCH on detail routes only in the opposite direction (those must be 403/404/405, so a 400 fails loudly: that part is good).

Required fix: for every list endpoint where `payload` is declared, first POST the payload as an own-tenant admin and require 201 (positive control), and add a registry flag `writable=False` that must be set explicitly (with a reason) for read-only endpoints. Then the cross-tenant POST may only be 201 with the row created in the actor tenant (assert via snapshot of the actor tenant and `tenant_id`), or 403/404/405. Drop 400 from `CREATE_OK`.

### F4 (Medium): detection is a substring match on the response body

`_attempt` only looks for `endpoint.marker(row)` inside the decoded body. Not detected:
- Headers. Probe 5: a list view that added `X-Total: <all-tenant count>` passed.
- Counts and ids. A view returning own rows plus `"count": <all tenants>` or foreign ids but not the marker string. (The probe views with count-only or id-only bodies were flagged only because the own-row positive control failed, which is accidental; add own rows to the body and the leak passes.)
- Escaped text. `JsonResponse` escapes non-ASCII (`é`); a marker with an accent would not substring-match. Markers are ASCII in the examples, but the registry does not enforce it.
- Existence oracles. 403 versus 404 is accepted either way, and the harness never compares a victim id with a nonexistent id, so "this id exists in another tenant" is not checked.

Required fix: (a) also scan response headers and `Location`; (b) compare the response for a victim id against the response for a guaranteed-nonexistent id (same status, same body shape, same headers except volatile ones); (c) for list endpoints, assert the returned length (or `count`) equals the number of the actor's own rows, parsing JSON when `Content-Type` is JSON; (d) require markers to be ASCII-safe or check both the raw and the JSON-escaped form.

### F5 (Medium): scenarios do not exercise the inputs that usually leak

Missing: `?search=`, `?ordering=`, `?filter` and `?tenant=<B>` / `X-Tenant` style selectors, pagination (page 2, `page_size`, cursor), more than one row per tenant, bulk endpoints, nested routes, and a member with an inactive membership or a deactivated tenant. Only one row per tenant is seeded, so pagination and ordering logic are never reached. A user who is a member of both A and B is not in the world fixture either.

Required fix: extend `Endpoint` with optional `query_params` (list of dicts attacked on every list GET, including a `tenant` param pointing at the victim) and seed at least two rows per tenant; add an inactive-membership user and a two-tenant user to `build_world`. Expected assertions are the same as today. This can be added incrementally with S2-xx, but the hooks should exist now.

### F6 (Medium): the write-snapshot path is not proven by the meta-tests

For `leaky-widget-detail` the write and delete helpers fail with `TenantMismatch: Widget belongs to tenant 2, current tenant is 1` (raised by the model guard from S1-04), not with "changed another tenant's data". So the claim in the `scenarios.py` docstring ("a write that slipped through is caught even if the response claimed to deny it") is untested: a leaky view that writes through `QuerySet.update()` or `bulk_update` (which bypass `save()` guards) was not tried. I did not build that probe; the snapshot comparison looks correct by reading, but only for `endpoint.model` and only for the victim tenant, so side effects on other models (cascades, audit rows, a related child) are not covered either.

Required fix: add a meta-test with a view that does `Widget.objects.all_tenants().filter(pk=pk).update(name=...)` and require the failure message to contain "changed another tenant's data". Consider an optional `Endpoint.also_snapshot: list[type[TenantOwnedModel]]` for related models.

### F7 (Low): meta-tests accept any AssertionError

`pytest.raises(AssertionError)` at `test_harness_meta.py:90,104,132` passes for any assertion, including a broken seed, a failing positive control or a wrong URL. Probe: for `leaky-widget-detail` the whole-scenario failure is the status check (`200 not in [403, 404, 405]`), good, but nothing pins it. Required fix: add `match=` with the expected reason on each (`"leaked"`, `"not in"`, `"changed another tenant"`).

### F8 (Low): the F6 role-bypass AST ban has gaps

Verified by probe, these are NOT flagged: `getattr(u, 'has_perm')('x')`, `from django.contrib.auth.decorators import permission_required`, `PermissionRequiredMixin`, `if user.is_superuser: return True`, string concatenation `'IsAdmin' + 'User'`, `from django.contrib import admin` (ModelAdmin permission methods). Aliased imports (`as X`), attribute access and settings dotted paths ARE flagged, as is the `importlib` literal form.

Required fix: add `permission_required`, `PermissionRequiredMixin`, `PermissionRequiredMixin`, `get_all_permissions`, `user_permissions`, `django.contrib.admin` and `is_superuser` / `is_staff` reads (outside `accounts/models.py`, where they are field definitions) to the ban; flag `getattr`/`hasattr` with a string constant from the banned set. Also assert at runtime that `settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"]` contains no banned class (this catches env-driven settings that an AST scan cannot see). Document that an AST ban is a tripwire, not a proof; the behavioural proof is `test_superuser_without_membership_gets_403` plus the per-endpoint superuser scenario, which are good.

### F9 (Low): source scan has blind spots

`production_sources()` excludes any file with a path part in `{tests, migrations, .venv, venv, __pycache__}`. A production module at `backend/accounts/tests/x.py` or `backend/foo/venv/x.py` is never scanned. It also does not scan `engine/` (fine today: no Django) or non-Python settings. Required fix: skip only `backend/tests`, `backend/.venv` and `*/migrations` by exact prefix.

### F10 (Info): what enumeration cannot see

The walker correctly recurses `include()`, namespaces (including nested), DRF routers, format suffixes and `re_path`; it rejects unnamed routes and it is not fooled by an allowlist of an include prefix (only leaf patterns are matched, so a prefix never matches). It cannot see: paths answered by middleware before URL resolution, ASGI/WSGI mounts that wrap the Django app, `request.urlconf` swaps, and patterns appended to `urlpatterns` after the resolver is cached (the `get_resolver` cache is not cleared between tests). `django.contrib.admin` and `static()` would appear as routes and fail as unregistered, which is the desired behaviour. Required action: none now beyond F2's grep for `urlconf` and a Rule: any middleware that returns a response without calling `get_response` needs its own cross-tenant test (human/PR checklist item).

## What works well (verified)

- Production probe: adding `path("leak/", leak_view, name="leak")` to `config.urls` makes the enumeration fail with "has no cross-tenant coverage" (Probe 1).
- An unnamed route cannot be covered; an allowlist entry needs a reason; stale registry and allowlist entries fail; double registration raises; an entry that is both registered and allowlisted fails.
- Leaky list view: flagged with "leaked another tenant's data". Leaky detail view: flagged for GET (`200 not in [403, 404, 405]`). A view that raises is reported as a failure (so a 500 or uncaught exception cannot count as denied). A 200 empty body on a cross-tenant detail request fails the status check.
- Both directions (A to B and B to A), every role, anonymous (401/403), authenticated no-membership (403) and superuser without membership (403), for all five methods on every URL. Positive control on own-tenant read.
- No existing test or production file was changed; `conftest.py` is new. Nothing weakens earlier suites.

## F5 follow-up from S1-05 / S1-07 (non-session auth) and design decision

Judgement of `test_auth_hardening.py`:
- `test_token_auth_with_role_permission_is_denied_403_and_view_never_runs` is a proper test: asserts 403, that the view body never ran and that the tenant context is clean. Good.
- `test_token_auth_without_role_permission_never_reaches_tenant_data` accepts `TenantContextMissing`. The outcome is safe (no data returned, loud), but in production an uncaught exception is a 500 and, depending on the error tracker, noise or an information leak; it is a fail-closed accident, not a designed denial. Acceptable as a regression pin, not as the design.

Design question (views with only `IsAuthenticated` under token/JWT auth run with no tenant). Options:
- A: leave it, rely on per-view `require(...)`. Risk: one forgotten permission class gives a 500 today but would become a leak the day anyone makes a model non-scoped or uses `all_tenants()`.
- B: make a tenant-required permission the DRF `DEFAULT_PERMISSION_CLASSES`. Fail-closed by default; every view needs an explicit opt-out (public views). Cheap and easy to test with the harness.
- C: have the S2-01 authentication layer set the tenant for token/JWT requests. Required eventually (the tenant must come from the authenticated principal), but it is a larger change and the permission layer must still not trust it.

Recommendation: B now, plus C in S2-01. B is a one-line settings change plus a permission class (backend-dev) and gives a deterministic 403 instead of an exception; it must be settled before S2-01 and S2-03 because both add authenticated endpoints and any token/JWT auth. C is the structural answer for token auth and should follow so the tenant is set by the same code that authenticates. Not A alone. Then extend the harness: run the outsider scenarios per registered endpoint also under token auth (today token auth is only exercised on two test-only views, so a real production endpoint with token auth is not covered by the per-endpoint scenarios). This is a human decision (it changes API defaults).

## Skipped production scenario test

`test_endpoint_is_cross_tenant_safe` is skipped only because `REGISTRY` is empty, and `/health` is allowlisted. Once a real endpoint is added, it must either be registered (then the scenario runs, no skip) or the enumeration test fails (verified by Probe 1). So the skip does not create a back door by itself. Two cheap hardening steps: (1) assert that the number of registered endpoints plus allowlisted names covers every enumerated name (already done) and (2) add `assert REGISTRY.endpoints or only-health` style guard: if any enumerated route is not allowlisted, the registry must be non-empty. Acceptable as is for S1-06; the real risk is F1/F2, not the skip.

## Required before approval

1. F1 fixed with meta-tests for both collision probes.
2. F2 fixed (use `settings.ROOT_URLCONF`, grep for `urlconf` overrides).
3. F3 fixed (positive control for create, remove 400 from the cross-tenant create outcomes).
4. F6 meta-test for a real write-leak (`update()`), F7 `match=` on meta-tests.
5. F4(a)(b)(c) at least headers, nonexistent-id comparison and list length.

F5, F8, F9 may be tracked as follow-ups with an owner and a sprint, but the `Endpoint` hooks for F5 should be added now so S2-03 does not need to change the harness API.

## Human decisions

- Option A, B or C for non-session authentication (recommended: B now, C in S2-01).
- Whether F5/F8/F9 follow-ups are accepted as a tracked task or must land in this PR.

Owning agent: `backend-dev` (all files under `backend/tests`). After fixes, `security` re-reviews.
