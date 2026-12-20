
---

# Re-review (commit 0bfbb39, "address security review findings")

Reviewer: security agent. Method: fresh scratch worktree of origin/task/S1-06-cross-tenant-harness at 0bfbb39, `DJANGO_DEBUG=1`, SQLite only (no Postgres locally; the Postgres CI run reported by backend-dev was not reproduced by me). Full backend suite on SQLite: 236 passed, 1 skipped (the empty production scenario parametrisation). Probe tests were written in the scratch tree, then the worktree was removed. Only `backend/tests` and this report differ from the previous review, no production file is touched.

## Verdict: APPROVED (tests-only PR), with one accepted gap and tracked follow-ups

No leaking or uncovered route that I could construct passes the gate, except a numeric leak carried only in a response header (G1 below), which no marker-based check can see. I judge G1 acceptable for merge as a documented, tracked gap because the PR adds no production endpoint, but it must be closed before S2-03 registers the first real list endpoint.

## Original findings, re-tested

| # | Result | Evidence |
|---|---|---|
| F1 | Fixed | `path("leak/", leak, name="health")` added to `config.urls` now reports both "url name 'health' is shared by different views" and "matches allowlist entry 'health' but its view is ..., not the pinned core.health.health". A second pattern named `widget-list` with another view is reported as shared by different views. DRF format-suffix variants of one viewset still pass (no complaint for `widget-detail` or `widget-list` suffix patterns). The allowlist now needs `view=` and pins the callback. |
| F2 | Fixed | The gate uses `settings.ROOT_URLCONF`; overriding it to the test conf made the gate fail on its routes, proving it follows the setting. New `_urlconf_offenders` tripwire flags `request.urlconf = ...`, `set_urlconf`, imports and function names. Static tripwire only: `setattr(request, 'url'+'conf', ...)`, `request.__dict__['urlconf']` and `getattr(m, 'urlconf')` are not flagged (Low, G4). |
| F3 | Fixed | A writable list endpoint registered with an empty payload fails with "own-tenant create expected 201, got 400". 400 is removed from `CREATE_OK` and a 201 must add exactly one row in the actor's tenant. Detail endpoints require own PATCH 200 and DELETE 204 first. `writable=False` needs a `read_only_reason` (raises otherwise). |
| F4 | Mostly fixed | Detected: victim vs nonexistent id (a view answering 403 for another tenant's id and 404 for a missing one fails with "reveals which ids exist"); list count leak in the body (`count=17, caller owns 8`); header containing a marker; escaped non-ASCII marker (raw, JSON-decoded and escaped forms are searched). NOT detected: a list view that adds `X-Total: <all-tenant count>` as a header passed undetected (G1). |
| F5 | Done | New Endpoint hooks (`extra_query_params`, `missing_kwargs`, `visible_count`, `also_snapshot`), two rows per tenant, `tenant=`/`tenant_id=`/`X-Tenant` selectors, search, ordering, paging; world now has an inactive-membership user and a deactivated tenant (outsider scenarios cover them). A user who is a member of two tenants is still absent (G3). |
| F6 | Fixed | A meta-test with an `update()` view asserts the message "changed another tenant's data"; snapshots also cover `also_snapshot` models. (My own probe view leaked on GET as well and was caught by the status check first; I did not reproduce the update-only path myself and rely on their meta-test, which passes.) |
| F7 | Fixed | Every `pytest.raises(AssertionError)` in `test_harness_meta.py` now has a `match=` for the specific reason (checked by reading all call sites). |
| F8 | Fixed (tripwire) | Now flagged: `getattr(u,'has_perm')`, `permission_required`, `PermissionRequiredMixin`, `.is_superuser`/`.is_staff` outside `accounts/models.py`, `'IsAdmin'+'User'`, `django.contrib.admin` imports, `get_all_permissions`, aliased imports. Not flagged: `getattr(u, 'is_'+'superuser')` and `getattr(user, 'is_staff')` (flag names via getattr; Low, G4). The runtime check of `REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"]` and `INSTALLED_APPS` (no admin) exists. Docstring honestly states it is a tripwire, not a proof. |
| F9 | Fixed | Exclusions are exact (top-level `tests`, `.venv`, `venv`, and a directory named `migrations` directly containing the file); `accounts/tests/x.py` is now scanned (meta-test present). |
| F10 | Documented | Limits and the middleware checklist item are written in `routes.py`. Not testable, human PR checklist. |

## Non-session authentication (Option B pending)

`test_auth_hardening.py` kept the two token tests with unchanged assertions and added a comment that they are a regression pin of today's behaviour, not a design decision, and that the DRF default must not be changed in this PR. I confirm they are an honest pin: the guarded view is denied 403 and never runs; the `IsAuthenticated`-only view raises `TenantContextMissing` and returns no data. The settings are unchanged (`DEFAULT_PERMISSION_CLASSES` still `IsAuthenticated`). Owner chose Option B on 2026-12-20: when the follow-up PR lands, the bare-view test must be rewritten to expect a clean 403 (not deleted), and S2-01 must add C. Until B merges, no endpoint with token/JWT authentication may be registered (human merge-gate item). Per-endpoint outsider scenarios under token authentication are still not run (G2).

## Remaining gaps

- G1 (Medium, before S2-03): numeric or non-marker leaks in headers (for example `X-Total`, `Link` with other-tenant counts) are invisible. Required later fix: a differential check on list GETs: seed an extra victim row, repeat the request as the actor, and require the response (body shape and non-volatile headers, including pagination counts) to be identical. This detects any victim-dependent output without markers.
- G2 (Medium, with Option B/C): run outsider and cross-tenant scenarios for registered endpoints under token/JWT authentication too, once an authenticator exists.
- G3 (Low): add a user who is an active member of both tenants (to prove the active-tenant choice cannot be steered by a selector).
- G4 (Low): AST tripwires (`urlconf`, role-bypass) are evaded by dynamic string building and `getattr` with concatenated names; accepted as tripwires, the behavioural tests carry the proof.
- G5 (Info): the production scenario test still skips while the registry is empty; acceptable because the enumeration test fails for any unregistered route (re-verified with an added leaky route).

## Human decisions

None new. Merge of this PR may proceed (it is tests-only). G1 and G2 should be recorded as tasks that block the first real endpoint registration (S2-03) and the token-auth work (S2-01), and the Option B follow-up PR needs its own security review.
