# Security review: S2-26 MFA enrolment link, replace authenticator, admin reset

- Task: S2-26 (Security-critical), FR-A4. Answers S2-02 review F3 (forced enrolment trusts the password alone) and F4 (no replacement, no admin reset).
- Branch: `claude/project-thread-e4xnvv`, commit `11255eb`, one commit on `origin/main` (`aa4c739`). Reviewed 2026-12-26.
- Owner decision, 2026-12-23: "MFA gets an admin-issued one-time enrolment link, a replace-authenticator flow and an audited admin reset."
- Method: I read the full backend diff and the code around it (`tokens.py`, `locking.py`, `lockout.py`, `throttle.py`, `step_up.py`, `views.py`, `authentication.py`, `services.py`, the audit services and allowlist, the harness, and the edited and new tests). I did not execute anything. The full backend suite, the PostgreSQL race tests, ruff and mypy are reported as passing on this commit. I relied on that report and did not run them. The races below come from reading lock order; I did not reproduce them.

## Verdict: APPROVED (no finding blocks the merge; F1 and F2 have deadlines)

The three flows do what the owner decided. While policy requires MFA, I found no practical way for a password to bind an authenticator without a live link. An old session, an old challenge, a pending secret, a tenant move and a password reset do not help. The one theoretical exception is a double race that needs a membership deactivated mid-request (F3).

Two findings need action:

- **F1 (Medium).** Someone who knows the password can enrol **before** policy requires MFA. A later promotion to approver accepts that authenticator. This needs an owner decision before the first real approver or before a role-change endpoint ships, whichever comes first.
- **F2 (Medium).** The admin reset can deadlock with a step-up on PostgreSQL. This PR introduces it. It fails closed. The fix is one line plus a race test, best made in this PR and required before the first deploy.

## Attacks tried, by reading

| Attack | Result |
|---|---|
| Password only, approver not enrolled, `enroll/begin` with the challenge | 403 `mfa_enrolment_link_required`. The check runs before any write, so it also cannot overwrite the real user's pending secret. |
| Pending secret made as a viewer, confirmed after promotion | Refused. `confirm_enrolment` reads the role again under the user lock (`mfa.py:351-355`). Confirming **before** the promotion works: F1. |
| Demote, disable, re-promote (S2-02 F3) | A link is needed again. |
| Pending secret started with a link that is then used, replaced or expired | Refused at confirm. `spend` is a conditional UPDATE on a live link, and the exception rolls back the activation. |
| Link of another user, another tenant, or the user's former tenant | `mfa_enrolment_link_invalid`. Lookup and spend both filter on the user and on the user's current active tenant. |
| Link alone, without the password | Opens nothing. A challenge or a session plus password is needed first. |
| Password reset or change after an admin reset | `mfa_reset_pending` is untouched. Every writer of the password uses `update_fields=["password"]`, so a stale object cannot clear the flag. The email reset issues no session. |
| Old verify challenge after a reset | No use: the credential and recovery codes are gone. An old enrolment challenge still needs the link. |
| Refresh racing a reset or a replacement | The token rows are locked, then updated from a fresh snapshot. The refresh loses with `token_revoked`, or its new record is revoked too. |
| Replacement with a stolen access token | `replace/begin` needs a fresh MFA proof and the password. `replace/confirm` needs a code from a secret shown only to whoever began, and a login that is still live. |
| Old authenticator or old recovery codes after a replacement | Dead. The swap, the new codes, the session revocation and the audit event are one transaction. |
| Non-admin, own account, or a foreign member id on link or reset | 403, 403, and a 404 identical to a missing id. The step-up and password checks run before the member lookup. |
| Admin demoted or deactivated during the request | `_lock` reads the actor again under lock and refuses. |

## Other checks that held

- **Link.** 256 random bits, only the SHA-256 stored, one open link per user enforced by the database, 24-hour life, token in the URL fragment. The response is `no-store`, and `IssuedLink` hides the URL in its `repr`.
- **Tenant isolation.** `MfaEnrolmentLink` uses the tenant-scoped manager. Both member endpoints are registered in the harness. The generic no-oracle scenario does not send POST, but `test_a_member_of_another_tenant_answers_like_a_missing_one` covers that case.
- **Re-authentication.** The admin always gives a password, counted before it is checked (5 per 15 minutes, then a lock), and a fresh MFA proof when they have MFA.
- **Throttling.** A wrong link counts in the same per-network lock and account ceiling as a wrong code.
- **Audit.** Every state change writes its event in the same transaction, routed to the tenant log. The operator command writes with no actor. No payload holds a link, secret or code. See F5 for gaps.
- **Key rotation.** `reencrypt_all` selects a row when either secret is on an old key and moves each one. A dry run opens both. The credential row lock serialises it with a replacement.
- **Migration 0010.** Additive. A pending enrolment that predates it has no link, so an approver cannot confirm it. This is the safe direction.
- **Dependencies.** None added.
- **Edited tests.** None weakened. Existing enrolment tests now obtain a link. The permission pins and the challenge-refusal list were extended. `test_lock_order.py` now also recognises `_lock_user`, which is a true wrapper of `locking.lock_user`.
- **Claims in `test_lock_order.py`.** "Nothing locks a membership after a user row" is true: I checked every caller of `lock_user`. The counts (6 in `mfa.py`, 4 in `services.py`) match the code. The scan works within one function and cannot see F2.

## Findings

### F1. An authenticator enrolled with the password alone is accepted after a promotion to approver. Severity: Medium. Owner decision; required before the first real approver or a role-change endpoint, whichever comes first.

Files: `backend/accounts/services.py:379` (`change_role`) and `:231` (`create_membership`); `backend/accounts/mfa.py:133` (`policy_for`) and `:351-355`.

An attacker knows the password of a viewer or buyer without MFA. They sign in, enrol their own authenticator (policy does not ask for a link) and confirm it. An admin later makes that user an approver. `change_role` does not look at the credential, `policy_for` is satisfied, and the attacker has both the password and the only valid second factor. They can pass the step-up that approvals will rely on. The real user is locked out, which may be noticed, but only at their next login.

The same applies to a user who enrolled in one tenant and is added to another as an approver, and to members already enrolled when `require_mfa_for_all` is turned on.

`test_a_secret_started_without_a_link_cannot_be_confirmed_after_a_promotion` covers an attacker who waits. It does not cover one who confirms first.

This does not block, because no HTTP endpoint or command changes a role today and the right behaviour is a product choice. The data needed already exists: a confirmed credential with `enrolment_link_id` empty was enrolled without a link. Options:

- (a) Treat such a credential as not enough for an approver: promotion resets it and issues a link. Strongest, but a legitimate user must enrol again. **Recommended for the approver role.**
- (b) The admin explicitly confirms, at promotion, that they checked the authenticator with the person. Audited.
- (c) Accept the risk, and state in the onboarding runbook that a future approver's MFA is reset before promotion.

Required fix (backend-dev, after the decision): implement it in `change_role` and `create_membership`, decide whether `require_mfa_for_all` follows the same rule, and add a test where the attacker confirms **before** the promotion.

### F2. Admin reset and step-up take the token and credential rows in opposite orders. Severity: Medium (availability; fails closed). Introduced by this PR. Required before the first deploy; recommended in this PR.

Files: `backend/accounts/mfa.py:449-451` (`admin_reset`); `backend/accounts/mfa_views.py:525-530` (`MfaStepUpView`).

- `admin_reset` locks the user row, then the token rows (`invalidate_all_tokens`), then deletes the recovery codes and the credential.
- `MfaStepUpView` does not lock the user row. It locks the credential in `check_code`, then updates the token row in `stamp_current_login`.

If a correct step-up holds the credential while a reset holds the token rows, each waits for the other and PostgreSQL aborts one. The admin gets a 409 `conflict`, the operator command shows a raw `OperationalError`, or the member gets a 500. Nothing is half-written and no check is bypassed.

The S2-20 review accepted step-up without the user lock because `disable` takes the credential before the token rows. `admin_reset` breaks that assumption. A step-up with a recovery code already had a similar inversion with `disable`: credential then codes, against codes then credential.

Required fix (backend-dev):

- Call `locking.lock_user(user.pk)` as the first statement of the transaction in `MfaStepUpView`, and answer `_unavailable()` when it returns None, as `MfaVerifyView` does.
- Add PostgreSQL race tests for admin reset against step-up, with a TOTP code and with a recovery code, holding the step-up between `check_code` and the stamp.
- State in `accounts/locking.py` that any transaction taking credential or recovery rows must hold the user lock first, even if it never updates the user row.

### F3. `policy_for` ignores a pending reset when the user has no active membership. Severity: Low.

File: `backend/accounts/mfa.py:133-146`.

The missing-membership check returns "not required" before `mfa_reset_pending` is read. Two effects:

- A reset user whose membership is then removed or deactivated can sign in with the password alone. They reach no tenant data. If the membership returns while that access token is live, the token works in the tenant without MFA for up to 10 minutes. The next refresh is refused.
- `begin_enrolment` and `confirm_enrolment` treat "no active membership" as "no link needed". The view refuses tenantless callers first, so this needs a membership deactivated between that check and the policy read, once at begin and again at confirm. Not practical, but it fails open.

Required fix (backend-dev, follow-up): check `mfa_reset_pending` before the membership. In both enrolment functions, refuse when the locked user has no active membership. Add a test for each.

### F4. A password change in flight during an admin reset can leave a live session. Severity: Low.

File: `backend/accounts/views.py:441-478` (`PasswordChangeView`).

The view checks MFA, freshness and the current password, then opens its transaction and issues a new login stamped "MFA proven now". It does not lock the user or check again. If a reset commits in between, the new login survives it. The attacker needs the password, a fresh proof and exact timing. The session cannot pass a step-up, because no credential is enabled, and it ends when the user enrols again. Until then it can use the account and refresh, up to the family's maximum life, which defeats "end every session".

Required fix (backend-dev, follow-up): inside the transaction, call `lock_user`, then confirm that the login behind the request is still live and that MFA is enabled exactly as it was before issuing the pair. Add a race test.

### F5. Attempts to enrol without a valid link leave no audit event at two points. Severity: Low.

File: `backend/accounts/mfa_views.py:310-311` and `:376-377`.

A begin without a link and a confirm refused for a missing or dead link both return without an event. The second is the exact signature of someone holding a secret they prepared before a promotion, and tenant admins would want to see it. Also, `mfa.enroll_confirmed` does not say whether a link was used, so F1 cases cannot be found in the audit log.

Required fix (backend-dev, follow-up): emit `mfa.enroll_failed` with fixed reasons (for example `link_required`, `invalid_link`) at both points, and add a boolean such as `with_link` to `mfa.enroll_confirmed`.

### F6. Notes. Severity: Info.

1. **Lockout slots.** A confirm refused for its link, and a begin with a link that ends in `mfa_already_enabled`, keep the slot they took. Five of them lock the user's own network for 15 minutes. The comment "nothing to count" at `mfa_views.py:377` is therefore inaccurate. It needs valid credentials (same class as S2-27 F5).
2. **Links outlive some changes.** A live link survives the demotion or removal of the admin who issued it, and a removal and re-creation of the member in the same tenant. It still needs the member's password and expires within 24 hours. Consider revoking open links in `remove_membership` and `deactivate_membership`.
3. **Password reset test.** `test_a_password_reset_does_not_lift_the_link_requirement` sets the password on the model instead of using the reset endpoint. The endpoint is correct as read. A test through it would pin that.
4. **Secret in `repr`.** `mfa.Enrolment` still shows the TOTP secret in its default `repr` (since S2-02). Give it the same treatment as `IssuedLink`.

## For other owners

- **infra:** `mfa_enrolment_link` prints a credential to standard output. The runbook must say to run it only in an interactive shell, never as a one-off service or job whose output is stored in the platform's logs. Any future error tracker must not capture local variables from `accounts/`.
- **design and frontend-dev:** the `/mfa-setup` page must read the token from the fragment, remove it from the address bar and history at once, keep it in memory only while the user signs in, and load no third-party script. No enrolment screen exists yet, so approvers cannot enrol through the web app until it ships.
- **Owner:** decide F1. The items already on your list (MFA for admins, a second admin for approver resets, emails) are unchanged. MFA for admins matters more now: an admin without MFA can issue links and reset members with only a password.

## Required before merge

Nothing. I recommend fixing F2 in this PR.

- **Before the first deploy:** F2.
- **Before the first real approver or a role-change endpoint:** the F1 decision and its implementation.
- **Follow-up task:** F3, F4 and F5.

## Status

APPROVED. If F2 is fixed in this PR, I need to re-review only that change. The human then reviews the PR line by line and merges it (Security-critical).
