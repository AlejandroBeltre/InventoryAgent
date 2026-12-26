# Security review: S2-30 read-only member list for administrators

- Task: S2-30 (Security-critical). `GET /api/members/`, for the Team verification screen (N25 in `docs/design/api-needs.md`, branch `origin/claude/project-thread-69z946`).
- Reviewed: the diff `415fa96..3b1fd75` only, 2026-12-26. Its base (S2-26) has its own review.
- Method: I read the diff and what it relies on (catalog base views and filters, permissions, tenant context, membership and link managers, token refresh, harness). I ran the backend suite on PostgreSQL 16 in a throwaway copy, probed the endpoint, and broke the code on purpose in eight ways to see whether the tests notice.
- Test result: 2366 passed, 4 skipped, 1 failed. The failure came from my copy, which lacked `.github/scripts/db-grants.sql`; it is not caused by this PR, and I did not re-run that test. ruff and mypy pass.

## Verdict: APPROVED (not blocked)

I found no way for a non-administrator, or an administrator of another tenant, to read anything through this endpoint. One Low finding is a test gap; the code it concerns is correct.

## What I checked

| Question | Result |
|---|---|
| Members scoped to the tenant | Yes. `Membership.objects` filters on the current tenant and raises without one. |
| `MfaCredential`, which has no tenant | Safe. The subquery is tied to `OuterRef("user_id")` of an already scoped membership, and only its existence is read. A database constraint allows one membership per user, so an administrator never sees the state of a user who belongs to another tenant. |
| Enrolment links | Scoped twice: by the tenant manager and by user. I moved a member with a live link from tenant A to tenant B: A no longer lists them, and B sees no link. |
| Permission on every method | `get_permissions` is overridden and always returns MANAGE_USERS, so the VIEW permission of the base class never applies. Buyer, approver and viewer get 403 on GET, HEAD, OPTIONS and POST. For an administrator, POST, PUT, PATCH and DELETE are 405. OPTIONS returns only the view's name and description. |
| SQL policy against `policy_for` | They agree. The test covers role, tenant setting, pending reset, inactive user and inactive membership in every combination. The only other input, an inactive tenant, cannot reach the endpoint. |
| Fields disclosed | Eight fields, all needed by the screen. No token, hash, secret, recovery code count, internal reason or elevated-approver flag. The response is `no-store`. |
| Search, ordering, filters | No injection. Ordering and filter names come from fixed maps, and values from fixed choices. `%`, `_` and quotes are literal; a null character, `--email`, `user__password` and unknown parameters are 400. |
| Audit | Nothing is written, so no AuditEvent is needed. A test confirms it. |
| Dependencies and licences | None added. |

**No fresh MFA proof on this read: acceptable.** Administrators must have MFA, so a login already proves it. The actions the list leads to (issue a link, reset) still need a fresh proof and the password. Requiring one here would put a code prompt on a page view and protect only emails and MFA states. The remaining exposure is an access token issued before the user needed MFA: it can read the list until it expires, because the refresh is refused without a proof. That is the existing rule for every endpoint, not something this PR adds.

**`reader_roles` does not weaken the harness.** The default is every role, so other routes run exactly as before. A role left out must get 403, and the isolation checks still run for it. Declaring admin-only on an open list fails, and a test proves it. Admin cannot be left out, and detail routes cannot use the option.

## Findings

### F1. No test notices if the link subquery loses its user or tenant filter. Severity: Low. Does not block.

Files: `backend/accounts/mfa.py:183` (`links` in `annotate_members`); `backend/tests/test_member_list.py:162`.

I made two changes, one at a time, and the member-list, tenant-context and member harness tests I ran still passed each time:

1. Without `.filter(user_id=OuterRef("user_id"))`, every active member shows the expiry of somebody else's link. The tests only look at the row of the member who has the link.
2. With `all_tenants()` in place of the scoped manager, a link from a user's former tenant would be shown.

The other six changes (permission override, membership scope, credential scope, pending reset, inactive member's link, `no-store`) were all caught.

Required fix (backend-dev, in this PR or a follow-up):

- In `test_a_live_link_shows_its_expiry_and_never_the_link`, also assert that every other row has `link_expires_at` null.
- Add a test: issue a link in tenant A, remove the member, add them to tenant B, and assert that B's list shows no link for them.

### F2. Notes. Severity: Info. No fix required now.

1. **Several tenants per user.** The list is safe partly because a user has one membership. `MfaCredential`, `User.is_active` and `mfa_reset_pending` belong to the account. If `accounts_membership_one_per_user` is ever dropped, each tenant's administrators would see changes made by another tenant. Record this next to that constraint, in the `Membership` docstring.
2. **Harness.** For a role outside `reader_roles`, the harness requires 403 on GET only. The dedicated test covers HEAD, OPTIONS and POST for this route. If a second route uses the option, move that check into the harness.
3. **Backlog.** `docs/backlog.csv` has no S2-30 row at this commit. The scrum-master should add it, marked Security-critical.

## Status

APPROVED. S2-26 must merge first, because this branch is built on it. If F1 is fixed by adding tests only, no re-review is needed. As a Security-critical task it still needs the line-by-line human review that CLAUDE.md requires.
