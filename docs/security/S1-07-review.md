# Security review: S1-07 Custom user model and roles

- PR #5, branch task/S1-07-user-roles (diff main...origin/task/S1-07-user-roles). Reviewer: security agent. Date: 2026-12-20.
- Requirements: FR-A2, FR-A4 (MFA itself is later), FR-F2/FR-F4 (nothing here may undermine them), CLAUDE.md rules 1-3, S1-05 review F5.
- Method: static read of the full diff and the changed tests. I did not run the suite or probes (read-only review from main). Statements below are by code analysis unless marked.

## Verdict: BLOCKED (two small fixes, F1 and F2; everything else accepted or assigned)

The design is sound: tenant access comes only from one fail-closed function, superusers get no bypass, the 403 path never enters a tenant context, permissions re-check the membership against the current tenant, and the DB constraints (one membership per user, valid role, elevated flag only on approver) are correct. It is blocked because the justification for exempting User and Membership from scoping ("isolation is by convention") has two cheap holes that should be closed in this PR, not deferred.

## What holds

- F5 from S1-05 is delivered: `User._resolve_access` checks user active, membership exists, membership active, tenant active, in that order, failing closed; it uses the plain Membership manager (no recursion). The middleware 403s for every authenticated user with no active tenant, including deactivated tenants and inactive users. Tests cover each reason.
- Middleware: runs after AuthenticationMiddleware (asserted by the existing order test). Django's ModelBackend.get_user rejects inactive users, so a stale session for a deactivated user becomes anonymous. Session auth reloads the user per request, so membership/tenant deactivation takes effect on the next request (no cache). Tenant context is entered with `tenant_context` (reset in finally). In the 403 path the context is never entered, so no tenant is set and any outer tenant is not exposed to a view (no view runs). Anonymous requests still run with a hidden/None tenant and fail loudly on tenant queries. The 403 body leaks only a reason code to the user about their own account.
- Superuser/staff: no code path consults `is_superuser` or `is_staff` for tenant access; test `superuser_without_membership_is_denied` pins it. `create_superuser` forces both flags; `create_user` forces both False unless the caller overrides via kwargs (acceptable, internal API).
- Permissions: every class calls `active_membership_for`, which requires an authenticated `User`, an active membership, a current tenant in context, and `membership.tenant_id == current.pk`. No tenant context: denied. Mixed-auth confusion (session user A sets tenant A, DRF authenticates user B by another scheme) is denied because B's tenant differs from the context. `DEFAULT_PERMISSION_CLASSES` is IsAuthenticated, so a view with no explicit class is not open to anonymous users.
- Role matrix vs SOW: buyer can create POs and cannot approve; approver can approve and cannot create or edit data; admin cannot approve (builder's choice, conservative and consistent with FR-F2: the roles that create or edit a PO cannot hold the approve action, so the later creator/editor-differs check is defence in depth, not the only barrier). Approve-risky needs approver role AND the flag (FR-F4). Nothing here weakens FR-F2.
- Role/flag DB constraints are correct and also stop a role change away from approver while the flag is set (the update fails rather than leaving a stale elevation). `one membership per user` is enforced by a DB unique constraint on `user`; no race.
- S1-05 tests: the two adapted files keep every assertion. In hardening, the monkeypatched fake user contract is replaced by real Users and Memberships through the real middleware (stronger). In scoping, the old parametrised test split into anonymous (still raises TenantContextMissing) and authenticated-but-tenantless (now 403 and the view must not run), which is the intended behaviour change from the owner decision. `test_middleware_hides_outer_tenant_for_anonymous` and the exception-clears test are untouched. No security test was weakened.
- Checks E001-E004: User and Membership are explicitly listed in TENANT_EXEMPT_MODELS, so E004 passes by classification, not by escape. `auth.Group`/`Permission` are framework models outside the project-app rule. The exempt list is justified for the middleware lookup (a scoped Membership would be unreadable before a tenant exists); see F2 for the missing enforcement of the "own membership only" claim.

## Findings

### F1. MEDIUM. Case-insensitive email uniqueness is enforced only in Python (fix in S1-07)

File: `backend/accounts/models.py:68` (`unique=True`, case-sensitive in Postgres) and `:82-85` (lower-casing only in `save()`).

`bulk_create`, `QuerySet.update(email=...)`, `update_or_create` paths that skip `save()`, raw SQL and future imports store mixed-case addresses. Two rows `A@x.com` and `a@x.com` can then exist. `get_by_natural_key` (`:57-58`) uses `email__iexact` with `.get`, which raises MultipleObjectsReturned: a 500 on login for both accounts (denial of service on a victim account by pre-registering a case variant). It is not a direct takeover, because each row has its own password, but account-identity ambiguity in an auth path is not acceptable, and invites (Sprint 2+) will create users in bulk. Also `create_user("  ")` passes the `not email` check and stores an empty email (`:38-40` checks before strip), and no `full_clean` runs on save.

Required fix: add `models.CheckConstraint(condition=Q(email=Lower("email")), name="accounts_user_email_lower")` and `models.UniqueConstraint(Lower("email"), name="accounts_user_email_ci_unique")` (plus a non-empty check), keep the Python normalisation, strip before the empty test in `_create`, and add tests for bulk_create/update with a mixed-case duplicate raising IntegrityError. Note `str.lower()` is not Unicode case-folding; either use `casefold()` consistently or document that only the ASCII local part is supported. Pick one and test it.

### F2. MEDIUM. The claim "a user only ever reaches their own membership" is not enforced (fix in S1-07)

File: `backend/accounts/models.py:1-9, 140` (`Membership.objects` returns every tenant's rows; `in_current_tenant()` is opt-in) and the builder's known gap "no direct-use ban on Membership.objects outside accounts/".

The two exempt models are the only unscoped, tenant-bearing, security-relevant tables. Any future serializer, viewset or admin that writes `Membership.objects.all()`, `User.objects.all()` or `User.objects.filter(email=...)` lists or lets a caller modify other tenants' users and roles. That is exactly the cross-tenant read/escalation the exemption invites, and the S1-06 harness only sees what it can route to, not what a queryset leaks inside an endpoint it considers covered.

Required fix, in S1-07 (small): extend the existing AST test that bans `all_tenants(` and friends to also fail on `Membership.objects`, `Membership._default_manager`, `User.objects`, `get_user_model().objects` and `Membership(` constructions outside `backend/accounts/` and migrations (empty allowlist), so the only way to touch them elsewhere is the named accounts API. Add `in_current_tenant()` plus a `for_user(user)` helper as that API. If the human prefers a structural fix (default manager of Membership scoped by current tenant with a separate explicit `unscoped` manager used only by `_resolve_access`), that is a design choice; report options before choosing.

### F3. MEDIUM. Membership tenant/user/role are mutable with no guard or audit (assign to the first task that writes memberships; name it before merge)

File: `backend/accounts/models.py:124-156`.

Nothing prevents `membership.tenant = other; save()`, creating a membership for a user in a tenant the caller does not administer, or self-promotion. There is no endpoint today, so there is no exploit now. The risk is that the user-management task writes these without checks. Assign to the task that adds membership writes (none exists in the backlog; scrum-master must add one before S2-03 depends on it, or fold it into S2-01/S2-02). Its Done-when must include: tenant and user immutable after creation (raise in `save()`, tested); the actor must be an admin in the same tenant (`require(Action.MANAGE_USERS)`); an admin cannot change their own role, flag or active state, and the last active admin of a tenant cannot be demoted or deactivated; setting `can_approve_risky` needs a distinct action and an AuditEvent; every change writes an AuditEvent (rule 5, S1-10 dependency). The PR for that task must be Security-critical.

### F4. LOW. No password validators configured (assign to S2-01; one-line fix is welcome here)

File: `backend/config/settings.py` (no `AUTH_PASSWORD_VALIDATORS`).

Django's default is none, so `createsuperuser`, `create_user` through the shell and any future signup accept `"a"`. S2-01's description already lists password validators, so this is not a leak now. Cheap to add the four standard validators in S1-07; if not, S2-01 owns it and its Done-when must test it.

### F5. LOW. 403 for every authenticated no-tenant user also blocks logout, password reset and invitation acceptance (assign to S2-01)

File: `backend/tenants/middleware.py:47-48`.

By owner decision this is intended, but the middleware has no exempt-path mechanism. A user whose tenant was deactivated cannot log out via the API, and a freshly created user without membership cannot complete onboarding while logged in. S2-01 must decide how: unauthenticated flows (login, reset) are unaffected; logout and password change need a documented, tested, explicit allowlist in the middleware (names of views, not prefixes), never a blanket skip. Raise as a Rule 9 question if the options differ; do not widen the middleware without a security re-review.

### F6. LOW. DjangoModelPermissions, IsAdminUser and `has_perm` would bypass the role matrix for superusers (assign to S1-06 harness / lint)

File: `backend/accounts/models.py:61` (PermissionsMixin gives active superusers `has_perm == True`).

Nothing uses them today. A later view with `DjangoModelPermissions` or `IsAdminUser` would let `is_superuser`/`is_staff` users act without any membership check (the middleware still requires a membership, so tenant isolation holds, but role separation would not). Add to the F2 AST test, or S1-06, a ban on `IsAdminUser`, `DjangoModelPermissions*`, `has_perm(` and `@permission_required` in `backend/` outside tests. Superuser creation should remain a console-only operation; there is no signup path that sets the flags, confirmed.

### F7. LOW. Performance and consistency of repeated membership lookups

File: `backend/accounts/models.py:87-115`, `backend/accounts/permissions.py:21-30`.

`get_active_tenant`, `get_tenant_denial_reason` (403 path) and each permission class re-query Membership (and tenant via select_related). That gives fresh state per check and is the safer choice, so no change required. The 403 path can compute the reason from a different DB state than the decision (a benign race that only changes the reason code). Optionally compute once per request and memoise on the request; if so, never cache across requests.

### F8. INFO

- `settings.py:65-66`: the comment "Project-app models that are deliberately not tenant-owned (checked by tenants.E004)" now sits above AUTH_USER_MODEL, not above the exempt list. Cosmetic.
- Known gaps from the builder: (a) no end-to-end non-session auth test: accepted, owed by S1-06 (row already says so); until then permissions deny when the context is absent, which is verified by `denied_without_tenant_context`. (b) direct-use ban on Membership.objects: promoted to F2 above, fix in S1-07. (c) no translation catalogue: the 403 detail uses `gettext` but there is no es catalogue, so CLAUDE.md rule 7 is not yet met for this message; assign to the first task that creates `locale/` (S1-12 or S2-01; scrum-master to name it) and note that the machine-readable `code` is stable. (d) no audit events: accepted, there is no mutation endpoint; the audit table (S1-10) must hook Membership/User changes, see F3.
- Rule 9: none of the choices here need a human decision except those in F2 (structural option) and F5 (logout handling), both flagged above.

## Required before re-review

1. F1: DB-level case-insensitive email uniqueness and lower-case/non-empty checks, with tests.
2. F2: AST/ban test for direct use of `Membership.objects`, `User.objects` and the Membership constructor outside `accounts/`, with the `for_user` / `in_current_tenant` API.
3. PR description lists: F3 assigned to a named membership-management task (scrum-master to create it), F4 and F5 to S2-01, F6 to S1-06, translation catalogue to a named task.

No application code was changed by this review.

---

# Re-review of commit 86c5b0b (2026-12-20)

## Verdict: APPROVED (with conditions recorded below; no blocker)

Method: this time I ran code. I checked out 86c5b0b into a scratch worktree (outside the repo, removed afterwards) with a fresh venv (Django 5.2, DRF, pytest-django), ran the suite (146 passed) and ran probes from a temporary test file that I deleted. Limits: the local run is on SQLite (settings_test default); no Postgres server was available, so Postgres-specific `lower()` behaviour is untested by me (CI reports Postgres green). No repo file was changed.

## F1 (email integrity): fixed for the stated attack, three low residuals

Probe results (SQLite):

| Probe | Result |
|---|---|
| bulk_create `A@x.com` when `a@x.com` exists | refused (IntegrityError) |
| bulk_create with no `@` | refused |
| `QuerySet.update(email="A@X.com")` colliding with an existing user | refused |
| `QuerySet.update(email="Z@X.com")` (mixed case, unique) | refused (check constraint) |
| `create_user("   ")` | ValueError |
| `create_user(" D@X.com ")` | stored as `d@x.com` |
| `get_by_natural_key("A@X.COM")` | resolves to `a@x.com` |
| bulk_create `" b@x.com"` (leading space) | ALLOWED, stored with the space |
| bulk_create `"@"` | ALLOWED |

The login DoS (duplicate case variants making `.get` raise MultipleObjectsReturned) is closed. Residuals:

- R1 LOW: the check only requires a contains-`@` and lower-case, so whitespace-padded or `"@"` emails can still be written by bulk/queryset paths. A padded duplicate `victim@x.com ` is a distinct identity that never matches a normal login, so it is not a takeover, but it is garbage in an auth key. Fix with a check `email = trim(email)` and a stricter shape check (for example `email LIKE '_%@_%'`), or document that the app layer validates addresses. Assign to S2-01 (signup/invite is where addresses first arrive from outside).
- R2 LOW: `save()` uses Python `str.lower()` while the constraint uses the database `Lower()`. Observed on SQLite: `K@x.com` (Kelvin sign) is stored as `k@x.com`, so a look-alike address collapses onto the ASCII one; `straße` and `STRASSE` stay distinct. Python lower-casing and Postgres `lower()` can differ for some non-ASCII characters (locale-dependent), in which case save() output can fail the check constraint with IntegrityError (a loud failure, not silent corruption). Not exploitable now. Required later, in S2-01: restrict addresses to what the email validator accepts and pick one normalisation (for example NFKC plus lower, or ASCII-only local part) with a test that save() output always satisfies the constraint. Email verification before any trust in an address is required anyway.
- R3 INFO: `normalize_email(...).lower()` plus save() lower-casing is redundant but harmless.

## F2 (unscoped Membership and User): the ban works as a tripwire only, it is not a barrier

Positive: `Membership.objects.for_user` exists and `_resolve_access` uses it; the offender test passes on the real tree; the ban detects all five literal forms it parametrises (probed: `User.objects`, `get_user_model().objects`, `u.memberships`, `queryset = User.objects.all()`, `Membership._default_manager`).

Evasions I demonstrated (the detector returned nothing):

- aliased import (`from accounts.models import Membership as M; M.objects`), module attribute (`accounts.models.User.objects`, `am.Membership.objects`), assignment alias, `getattr(Membership, "objects")`
- `U = get_user_model(); U.objects` (only caught when the variable is literally named `User`)
- `apps.get_model("accounts", "Membership").objects`, `type(request.user).objects`, `User._meta.default_manager`, `django.contrib.auth.get_user_model().objects`, the reverse accessor `tenant.membership_set` (related_name is `+`, so this one does not exist at runtime), and construction through an alias (`M(user=u)`).

So the ban catches the common accidental spelling but not a renamed one. That is acceptable for a lint, not as the guarantee that exempting these models depends on.

Judgement: not a blocker today, because no endpoint, serializer or admin touches either model, and S1-06 harness plus human review gate the first one that does. But it must not be mistaken for enforcement. Conditions:

1. Cheap tightening, required in the membership-management task named for F3 (before any endpoint exposes users or memberships): also ban any import of `Membership` from `accounts.models`, any use of `get_user_model`/`settings.AUTH_USER_MODEL` model lookups, and `apps.get_model` outside `accounts/` (name-based, so aliasing is caught at the import line), and treat `getattr`/`type(...)` on a user as banned in review. The only allowed outside surface is `user.get_active_membership()` and `Membership.objects.in_current_tenant()` via a small accounts service module.
2. Human decision (Rule 9, not mine to make): whether to adopt the structural option (Membership default manager scoped to the current tenant, with a single explicit unscoped path used only by `_resolve_access`). It removes the dependence on lint and I recommend deciding it before the membership-management task starts. The builder was right not to choose it.

## Other items from the first review

- F4 password validators: present (the four standard ones); I confirmed settings contain them and the suite passes with them. Closed. The test factories use passwords that pass or bypass validation only through `set_password`, which does not validate; fine.
- F3 (membership mutability and audit), F5 (403 versus logout/onboarding), F6 (admin/model-permission classes), translation catalogue, non-session auth test (S1-06): unchanged assignments, still open and still owned by the named tasks. The PR description must name them; scrum-master must create the membership-management task, which is Security-critical.
- No regressions: the adapted S1-05 tests still pass (146 total), and I did not find a weakened assertion in the new commit's changes to `test_tenant_hardening.py` beyond the added F2 tests.

## Required before merge

None blocking. Record the conditions above (R1/R2 to S2-01; F2 tightening and the structural-manager decision to the membership-management task) in the PR description and backlog notes. Human review of this Security-critical PR is still required.
