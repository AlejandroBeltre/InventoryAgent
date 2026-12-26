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

---

# Re-review 1: head `415fa96` (2026-12-26)

- Reviewed: `git diff 11255eb..HEAD -- backend`. The merge of `main` (`196d563`) brings documentation only.
- Method: I read the code and ran no tests. As reported by the coordinator: the whole suite ran on PostgreSQL 16 in 7 parts with one stale assertion failing in `tests/test_mfa_api.py`; that assertion was fixed and only that file was re-run. The race tests, ruff, format, mypy and `makemigrations --check` are reported clean. There has been no full green run on `415fa96`, so CI must be green on it before the merge.
- Two product choices reached me through the coordinator, and I found neither recorded in `docs/`:
  - MFA is required for admins (reported as an owner decision, 2026-12-26).
  - The F1 rule (option (a), extended to admins) is a default the coordinator chose. The owner still has to confirm it.

## Verdict: APPROVED (no finding blocks the merge)

F1 to F5 are fixed. The re-review adds one Low finding (R1) and some notes.

## Original findings

| Finding | Status |
|---|---|
| F1 | **Fixed for approver and admin, pending the owner's confirmation.** `_drop_self_made_mfa` (`services.py`) runs in the same transaction as `change_role`, `create_membership` and the bootstrap. It resets an authenticator with no enrolment link of the current tenant and audits it as `role_granted`. |
| F2 | **Fixed.** `MfaStepUpView` locks the user row first. The race test holds the step-up after `check_code`, for TOTP and for a recovery code. |
| F3 | **Fixed.** The pending reset is read with or without a membership. Begin and confirm refuse without an active membership, and a refusal rolls back the confirm. |
| F4 | **Fixed.** The password change locks the user and refuses if its login was revoked. The test places the reset exactly between the checks and the transaction. |
| F5 | **Fixed.** `link_required` and `invalid_link` are audited, and `mfa.enroll_confirmed` carries `with_link`. |
| F6 | Items 3 and 4 are fixed. Items 1 (lockout slots) and 2 (open links outlive membership changes) stay open as Info. |

## The specific questions

**Lock order in the promotion path.** It is membership rows, user row, token rows, recovery codes, credential. I found no cycle:

- Nothing that holds a user lock then asks for a membership row.
- Enrolment, replacement, disable, step-up and verify all start with the user row, so they queue behind the promotion or ahead of it.
- A refresh never takes the user lock. Its insert needs only FOR KEY SHARE, which does not conflict.
- `set_require_mfa_for_all` takes the admin membership rows before the tenant row, so it queues behind any promotion in that tenant.
- The bootstrap holds the tenant row and then takes the user row. The reverse needs a transaction that holds that user and writes to that tenant's audit log. The user has no committed membership yet, so their events go to the platform log.

**Promotion against an enrolment in flight.** If the enrolment commits first, the promotion sees the credential after it gets the user lock and removes it. If the promotion commits first, the enrolment reads the new role and needs a link. The user row is locked even when there is nothing to remove, which is what makes this hold.

**Can an approver or admin still have an authenticator that only the password vouched for?**

| Route | Result |
|---|---|
| Promotion, new membership, first-admin bootstrap | Closed. |
| Membership deactivated, promoted, then reactivated | Closed. The reset runs at the promotion even while the membership is inactive, and nobody can enrol without an active one. |
| Deactivated account | Promotion is refused while it holds such an authenticator. No code path reactivates accounts today. |
| Tenant switch | Closed. A link of another tenant does not count. Returning to a tenant whose own link was used keeps the authenticator, which is correct. |
| Demote, disable, enrol again by choice, re-promote | Closed. The new credential has no link. |
| Replacing the authenticator | Keeps its origin: a self-made one stays self-made and is removed at promotion. |
| `require_mfa_for_all` turned on | Buyers and viewers keep a self-made authenticator. It is removed if they are promoted. See N1. |
| Approvers and admins who enrolled before this rule existed | Not covered, because the check runs only when a role is granted. See N2. |

**First-admin bootstrap.** The new admin has no usable login until the operator runs `mfa_enrolment_link`, and the command's help says so. A dry run rolls the reset back too.

**Admins with an existing session and no MFA.** They cannot issue a link or reset a member: `FreshMfa` needs an enabled credential. No endpoint changes roles, flags or settings today. Until the access token expires (10 minutes) they can read tenant data and write catalog and history data, as before. The refresh is refused, but see R1.

**Edited tests.** None weakened. The login and lockout tests moved from the admin to the buyer because an admin login now stops for MFA; I compared `test_auth_api.py` mechanically and only the account changed. `World.client_for` now stamps an MFA proof only for users who have MFA enabled. The harness gives its admins MFA, so the cross-tenant attempts reach the member lookup instead of stopping at the step-up.

## New findings

### R1. A password change renews a session that MFA policy should have ended. Severity: Low. Required before a role-change endpoint ships.

File: `backend/accounts/views.py:441-444` and the `issue_token_pair` call at the end of `PasswordChangeView.post`.

The view asks for a proof only when MFA is **enabled**, not when it is **required**. Take someone who holds the password and a live session of a user who has just become an admin or approver without MFA. The refresh is refused, but each password change returns a new 10-minute access token. Repeating it, by alternating two passwords, keeps a session without MFA alive with no limit. The same holds after `require_mfa_for_all` is turned on.

This existed for approvers before this PR and now covers admins. It does not pass any `FreshMfa` check, so approvals, links and resets stay protected. It changes the victim's password each time and is audited. The exposure is ordinary reads, plus catalog and history writes for an admin.

Required fix (backend-dev):

- In the transaction, when `mfa.requires_mfa_proof(user)` is true and the caller gave no proof, change the password and revoke the sessions but issue no tokens, or refuse with `mfa_required_relogin`.
- Also end the member's sessions whenever a role that needs MFA is granted and they have no MFA. That closes the remaining 10 minutes.
- Add a test for each.

### Notes. Severity: Info.

- **N1.** Decide whether `require_mfa_for_all` should also remove self-made authenticators of buyers and viewers. I see no need for the MVP: they cannot approve, and a promotion removes them.
- **N2.** Nothing is deployed yet, so no approver or admin predates the rule in production. If any shared environment has such accounts, reset them once with `mfa_enrolment_link --reset`.
- **N3.** When the promoted membership is inactive, `mfa.admin_reset` goes to the platform log, because the user has no active tenant. Tenant admins see the role change but not the reset.
- **N4.** `frontend/src/locales/en.json` and `es.json` have texts for `role_approver` and `tenant_setting`, but none for `role_admin` or `admin_reset`. Frontend-dev and design must add both before the security screen ships.

## Required before merge

No code change. Two conditions for the human who merges:

- CI is green on the final commit.
- The owner confirms the F1 rule and the MFA requirement for admins, and both are recorded in the backlog.

**Before a role-change endpoint ships:** R1.

## Status

APPROVED at `415fa96`. The human then reviews the PR line by line and merges it (Security-critical).

---

# Re-review 2: head `5012130` (2026-12-26)

- Reviewed: `git show 5012130 -- backend` only (the R1 fix). I read the code and ran no tests. As reported by the coordinator: the whole suite ran on PostgreSQL 16 and only one test failed, on its old expectation; it was updated and its file re-run. CI must be green on this commit.

## Verdict: APPROVED. R1 is closed.

- **Password change.** The check runs in the transaction, under the user lock, after the live-login check and before the password is written. A caller without a proof gets 401 `mfa_required_relogin` when MFA is now required, and nothing changes. A user with MFA enabled still needs a fresh proof first, so `has_mfa` does not open a way around it.
- **Role granted.** A member without MFA who becomes an approver or admin loses every session in the same transaction. A member whose authenticator came from a link of this tenant keeps theirs, which is correct. A self-made authenticator is still reset.
- **Lock order.** Membership, user, tokens: unchanged. A password change or refresh racing the promotion either commits first and is revoked, or sees the revocation and is refused.
- **`REVOKED_BY_ROLE`.** It belongs with the deliberate MFA revocations. Only a token that was never rotated gets `token_revoked`; replay of a rotated token still raises the reuse alarm.

**Changed test: not a weakening.** In `test_a_secret_started_without_a_link_cannot_be_confirmed_after_a_promotion`, the old session now stops at authentication (401), which is earlier and stricter than the 403. The link rule itself is still asserted through a new login, for both confirm and begin, and the test still ends by checking that MFA is not enabled. The removed `test_a_setup_begun_before_a_promotion_cannot_be_confirmed_after_it` covered the same case for a buyer, so no coverage is lost.

**Remaining exposure (Info, accepted).** A login whose policy check ran just before the promotion can still be issued a token just after it. That token lasts at most 10 minutes, cannot be refreshed or renewed by a password change, and passes no `FreshMfa` check. This is the residual already accepted in S2-20. Turning on `require_mfa_for_all` also leaves current access tokens valid for up to 10 minutes.

## Required before merge

No code change. The two conditions from re-review 1 still stand:

- CI is green on the final commit.
- The owner confirms the F1 rule and the MFA requirement for admins, and both are recorded in the backlog.

## Status

APPROVED at `5012130`. The human line-by-line review for Security-critical PRs still applies.
