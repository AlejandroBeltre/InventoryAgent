# Security review: S2-25 OpenAPI schema (drf-spectacular)

- PR: #35, branch `task/S2-25-openapi`, head `75df217`
- Reviewer: security agent (read-only), 2026-12-23
- Method: scratch worktree of the branch (SQLite, `DJANGO_DEBUG=1`), drf-spectacular 0.30.0 and its pure-Python dependencies installed into a separate scratch directory (not the shared venv). Ran `tests/test_openapi_schema.py` and `tests/test_auth_tenant_context.py` (34 passed), part of `tests/test_history_api.py` (no failure in the portion that finished before the run was moved to the background; it then exited 0) and my own probe test against `/api/schema/` (deleted afterwards). The full backend suite was started but did not finish in the time the machine allowed, so I did not see it complete; CI is the authority for the rest. No Postgres was needed. No code was modified.

## Verdict: APPROVED

No blocking finding. The exposure design is sound: off by default outside DEBUG, 404 before authentication when off, a tenant-member check when on, no browsable UI. Two Low findings (uncached generation, a distinguishable 404) should be fixed in a follow-up; they matter only if the endpoint is ever switched on outside development.

## What was checked and held

| Question | Result |
|---|---|
| Default in production | `API_SCHEMA_ENABLED` is `"1" if DEBUG else "0"` (`config/settings.py`, new block), parsed with `parse_strict_bool`: a typo stops startup (tested by `test_schema_setting_defaults_follow_debug`). `DEBUG` itself is true only for the exact string `1`; unset or any other value is production mode, so the default is off. Turning it on in production needs an explicit `API_SCHEMA_ENABLED=1` by the human. |
| Off: who gets what | `ApiSchemaView.initial()` raises `NotFound` before `super().initial()` (authentication and permission). Probe: anonymous, a signed-in member and POST all get 404 `{"code":"not_found"}`; no schema content, no auth-dependent difference between anonymous and member (same status, body, headers). |
| On: who gets the schema | Probe results: anonymous 401; user with no tenant 403; inactive member 403; user of a deactivated tenant 403; active member of any role (viewer tested) 200. The permission is the project default `TenantRequired`, and the view uses `TenantAPIView` (same tenant context as every other view); the cross-tenant harness lists the route with a reason, and `test_auth_tenant_context` pins its permission class. |
| Browsable API and negotiation | Renderers are only the OpenAPI YAML and JSON renderers. `?format=api` gives 404, `Accept: text/html` gives 406, `Accept: application/json` or `?format=json` gives JSON, `*/*` gives YAML; errors (including 401, 403, 404, 406) come back as the project JSON error body (the view forces the JSON renderer in `handle_exception`). No Swagger UI, Redoc or CDN asset is served; `SERVE_INCLUDE_SCHEMA` is false. `Accept-Language` does not change the output (generation runs under `translation.override("en")`). Response carries `Cache-Control: no-store`. |
| Content of the schema | It lists exactly the 13 API groups already routed (auth, MFA, catalog, history); no admin, debug, Django internals, or health routes. Examples are generic (`api.example.org`). No secret, key, signing setting or real-looking data. It does document error codes per endpoint (for example `account_locked`, `token_reuse_detected`, `step_up_required`); those codes are what the endpoints return anyway and are needed by clients; none distinguishes known from unknown accounts. See F3 for two small internal references. |
| Behaviour changes | The auth views gained `@extend_schema` metadata only (decorators and an import block; the diff of `accounts/views.py` and `accounts/mfa_views.py` contains no logic change). `history/filters.py`: `choice_param` now returns a frozen dataclass whose `__call__` has the same condition (`raw not in choices`), the same error code `invalid_filter`, the same message text and the same `param` extra as the closure it replaces (compared with `origin/main`); I ran it with `c`, empty, `A`, `a ` and `a,b` against choices `(a, b)`: every one raises the same 400 `ApiError` with `The filter kind must be one of: a, b.`; a valid value returns the input unchanged. The history API tests that finished pass. |
| Harness | One `ALLOWLIST.allow("api-schema", ...)` was added with a specific reason (static description, no tenant-owned model, gated) and the pinned-permission map gained one entry. Nothing else in the harness changed. |
| Drift test | `test_committed_schema_matches_the_code` compares the committed `backend/openapi.yaml` text with the freshly rendered YAML and fails with a diff and the regenerate command; a stale file cannot pass. `test_generation_is_warning_free_and_the_schema_is_valid_openapi` fails on any drf-spectacular warning and validates the document; `test_generation_is_deterministic_across_processes` re-renders in a fresh interpreter with a different hash seed and requires identical bytes; `test_every_api_route_is_documented_and_nothing_else` ties the schema to the URL conf, so a new route without a schema entry, or a removed route, fails. The suite ran green here (my run: the whole file passed). |
| Private method override | `ProjectAutoSchema._map_basic_serializer` calls `super()._map_basic_serializer(...)`. If a drf-spectacular release renames or removes it, generation raises `AttributeError` and the drift tests fail loudly; if its behaviour changes, the YAML differs and the drift test fails. The `<0.31` upper bound means a new minor release is only taken after a deliberate change. Acceptable. |
| PyYAML and jsonschema | The project code uses `yaml.safe_load` only (tests); drf-spectacular's renderer only dumps YAML. `jsonschema` is reached at runtime only through `drf_spectacular.validation.validate_schema`, which the export command and the tests call; the served view does not import it. No `yaml.load` on untrusted input exists in the branch. |
| Licences (installed package metadata) | drf-spectacular 0.30.0 BSD-3-Clause; inflection 0.6.1 MIT; jsonschema 4.26.0 MIT; jsonschema-specifications 2025.9.1 MIT; referencing 0.37.0 MIT; rpds-py 2026.9.1 MIT; attrs 26.1.0 MIT; PyYAML 6.0.5 MIT; uritemplate 4.2.0 BSD-3-Clause OR Apache-2.0. All permissive, matching the PR. Version numbers are plausible for the date; no other package name is unusual. |
| mypy exclusion | `untyped_calls_exclude = ["drf_spectacular"]` only relaxes untyped-call errors for that package; nothing else is loosened. |

## Findings

### F1. The schema is regenerated on every request, with no cache and no throttle. Severity: Low (only when the endpoint is enabled).

File: `backend/core/schema_view.py` (`get` calls `build_schema()`), `backend/core/openapi.py:366` (`build_schema`).

In my probe one call cost about 0.66 s of CPU on the review machine and returned about 100 KB (YAML) or 200 KB (JSON). Any active member of any tenant, including a viewer, can call it repeatedly; 40 consecutive calls were all answered 200 (no throttle). It is off by default outside DEBUG, so production is not exposed unless someone enables it. Also `build_schema` resets and reads the process-global `GENERATOR_STATS`, so two concurrent requests in one worker process could interfere with each other's warning bookkeeping (a spurious `SchemaGenerationProblem`, or a missed warning).

Required fix (follow-up, before anyone sets `API_SCHEMA_ENABLED=1` outside development): generate once per process (a module-level cache filled on first use, guarded by a lock) and serve the cached bytes for both formats; the schema cannot change while the process runs. Optionally add a DRF scoped throttle for the route.

### F2. A disabled route answers differently from a route that does not exist. Severity: Low (information, not a leak of data).

File: `backend/core/schema_view.py` (`initial`).

Off: `GET /api/schema/` returns JSON `{"code":"not_found","detail":"Not found."}` (content type `application/json`), while a truly unknown path returns Django's HTML 404 page. A caller can therefore tell that the route exists but is switched off. The route is documented and anyone can read the repository, so no secret is exposed. If identical behaviour is wanted, raise `django.http.Http404` from a plain view or a URL conf that is not registered when the setting is off (register the route only when `API_SCHEMA_ENABLED` is true). No action required for approval.

### F3. A few implementation names appear in operation descriptions. Severity: Info.

File: `backend/openapi.yaml` around lines 498-503, generated from the docstring of `TokenRefreshView` (names `AUTH_REFRESH_HEADER_*`, `AUTH_ALLOWED_ORIGINS`), and line 471 (the logout description mentions the token family). These are internal setting names, not values. They do no harm to a tenant member and the file is in the repository, but a client contract should describe the header and origin rule, not the setting names. Replace those docstring-derived descriptions with an explicit `description=` in `@extend_schema`. Not required.

### F4. Notes for the owner and for infra. Severity: Info.

1. The committed `backend/openapi.yaml` is the artefact for tools (the OpenAPI types task S2-xx): the endpoint is not needed in production. Keep `API_SCHEMA_ENABLED` unset in every Railway environment; the human must not set it to `1` there without F1 done.
2. Whichever of PR #32 and this PR merges second must regenerate `openapi.yaml` (the drift test enforces it); not a finding.
3. The CI job already installs from `pyproject.toml`, so the new dependency is installed there; there is still no lock file for the Python tree (carried over from the S2-01 review) and the dependency scan task should add one so that drf-spectacular's exact version is recorded.

## Required before merge

Nothing. F1 and F2 are follow-ups (small task for backend-dev); F3 and F4 are notes.

## Human-only items

Do not set `API_SCHEMA_ENABLED` in production without first having F1 done and a reason to expose it; confirm the new dependency set (all permissive) for the licence rule.

## Status

APPROVED. The human merges after the standard diff read (Standard review in the backlog; the exposure review is this file).

## Addendum: full-suite run (2026-12-23)

The full backend run I had started finished after the report was written: 575 passed, 5 skipped, 1 failed (`tests/test_harness_meta_s203.py::test_correct_paginated_views_pass_every_scenario[paged-widget]`), stopped by `-x`, in 16 minutes on a machine that was also running my probe and other test runs. I re-ran that test alone (passed) and the whole file `test_harness_meta_s203.py` (27 passed) on the same branch head, so I treat the one failure as load-related and not caused by this PR; CI on the PR is the authority. The verdict stays APPROVED. If CI shows the same test failing, the backend-dev agent should look at it first (it is a harness meta test that does not touch the schema code).
