# Security review: S2-26 and S2-29 design (PR #40, design round 4)

- PR: #40, branch `claude/project-thread-69z946`, commit `02b7e83` (base `3f531ca`).
- Scope: `docs/design/` specs, mockups and copy, and the mirrored `frontend/src/locales/{en,es}.json`. No application code, configuration or dependency changes (checked against the file list).
- Requirements: FR-A1, FR-A2, FR-A4, FR-A5, FR-F5, CLAUDE.md rules 1, 2, 3, 5, 7, 8; S2-02 review F2, F3, F4, F9; S2-21 review, decimal-quantities recommendation.
- Method: read the whole diff and the surrounding specs; compared both languages key by key; traced every untrusted value in the changed mockups to its HTML sink; compared the design with the unmerged backend PRs #41 (S2-26, `11255eb`) and #42 (S2-29, `19ff935`) to see whether the contract it assumes will hold. I read only the parts of #41 and #42 that the design relies on: this is **not** their security review. I did not run the mockups in a browser. Nothing outside `docs/security/` was changed.

## Verdict: APPROVED. The PR is not blocked.

No required fix before merge. The design closes S2-02 F3 and F4 as recommended, and no screen, state or copy weakens a project rule. The findings below are Low or informational corrections to the documents, plus conditions that the backend and frontend PRs must meet. **D1 is the important one: the design relies on an administrator MFA rule that PR #41 does not enforce yet.** It blocks release of the Team verification page and its endpoints, not this PR.

## What I checked

| Question | Result |
|---|---|
| Token and `enrolment_url` | Good. The token is in the URL fragment, read into memory, removed from the address bar at once, never stored or logged (`flows.md` "One-time link", `handoff-checklist.md`, `components.md`). The administrator sees the link once and it is cleared when the dialog closes. The member list exposes only `link_expires_at`, never the link (`api-needs.md` N25). Gaps: F2. |
| Re-authentication for administrator actions | Good. Step-up when not fresh, then the password every time, for both create link and reset (`flows.md`, `team.html` `start` and `ask`). Depends on D1. |
| Re-authentication for replacement | Good. Step-up, then the password. A recovery code is accepted, as everywhere (S2-02 F9). |
| Old authenticator until confirmation | Good. It works until the new code is accepted; cancel, wrong code and timeout leave it in place. Specs, copy and views agree in both languages. |
| Session revocation | Good. Replacement ends the other sessions; reset signs the member out everywhere; enrolment ends the other sessions. |
| Enumeration and link status | Good. Opening a link shows a plain sign-in form: no email, no name, no validity check. A wrong password gives the generic `login_failed`. `link_required` and `link_invalid` appear only after the correct password. Unknown, used, replaced and expired links share one message. |
| Administrator only, tenant scope | Good. Absent from the navigation and 403 by URL for other roles; N25 is specified as admin only and tenant-scoped. The server is the control (D3). |
| Self-reset | Good. No action on the own row and `self_change_refused` is mapped. A sole administrator goes to support and the operator command. |
| MFA required for administrators | Specified (Q26). It is stricter than FR-A4 and does not contradict it. See D1. |
| Audit statements | Good. "The reset is recorded in the audit log under your account" is true of #41 (`mfa.admin_reset` with the actor). See F6. |
| Copy that promises weaker behaviour | None found. The copy tells the administrator to verify who is asking and never to send the link with a password. |
| Spanish and English | 589 keys in each language, same key sets, matching placeholders, no HTML in any value, and the copy files equal the frontend locale files byte for byte. The security statements mean the same in both. |
| HTML injection in the mockups | None found. Emails, form values and read-back text are escaped or set with `textContent`; the hash is matched against a fixed list of views. |
| Secrets | None. The link uses `app.example.com` with an invented token; the setup key is the well-known documentation sample; recovery codes and people are invented. |
| Approval integrity (rule 1) | Not touched. An administrator who resets an approver and keeps the link still needs the approver's password. |
| Decimal rules | Match the S2-21 recommendation. See below. |

### Decimals against the S2-21 recommendation

- At most 3 decimals; a finer number is refused, never rounded or cut (`val.max_decimals`, `import.row.max_decimals`). "1.0000" is refused too.
- Digits and one point only. Comma, spaces, exponent, plus sign and a missing leading digit are refused.
- Values travel as strings, never through floating point; rounding is allowed only to display a purchase total.
- Limits are correct: above 0 for sales, purchases, minimum order and pack size; 0 or more for counts; not 0 for adjustments.
- The maximum, 99,999,999,999.999, is right for `numeric(14,3)`. Correction to my own S2-21 review: its suggested test value 999999999999.999 has 15 digits and does not fit. #42 correctly refuses it.
- Fractions for countable units were left to the human in S2-21; `APPROVALS.md` and Q19 record the decision.
- The read-back line ("Reads as 1.5 kilograms.") is a real safeguard against "1.500" meant as fifteen hundred.

## Findings in this design

All are for the `design` agent. None blocks the merge; they can be fixed here or in the next design PR, and before the screens are built.

### F1 (Low): the roles matrix contradicts Q26
`docs/design/README.md:58` still says the MFA step is "provisional (S2-02: required for approvers, optional for all if tenant setting)". A developer reading it would not require MFA for administrators.
Fix: say it is required for approvers and administrators, for everyone when the tenant setting is on, and after a reset until the member enrols again.

### F2 (Low): the link contract leaves out three handling rules
`docs/design/api-needs.md` N21 and N24, `docs/design/flows.md` "One-time link".
1. `no-store` is asked for enrolment and challenge responses, but not for the two responses that carry `enrolment_url`, nor for `replace/begin` and `replace/confirm`, which carry the secret and the recovery codes.
2. "Never logs it" does not name the likely leak: an error tracker (NFR-9) that records the page URL at start-up. The fragment must be removed before the error tracker, analytics or any other script reads the location, with `history.replaceState` so that no history entry keeps it. The page should load no third-party resource.
3. "Unknown, used, replaced, and expired" leaves out "issued to another person". It must give the same `link_invalid` answer.

Fix: add these three rules to the two documents.

### F3 (Low): what the link does for a member who is not required to use MFA is undefined
`team.html` offers "Create one-time link" for any member without MFA, including one for whom it is optional (the buyer in the sample data). That member signs in through `link_signin`, receives a normal session and no enrolment challenge, and the spec does not say what follows. The link would be dropped without a word and stay live until it expires, although the copy says "Sign in ... to use it". Exposure is small because the password is still needed.
Fix: choose and specify one: offer the action only when MFA is required and not set up, or continue to setup after sign-in with the link and the password.

### F4 (Low): "First enrolment needs a one-time link" is broader than the flow
`flows.md`, end of "Forced enrolment at login", states it for every first enrolment, while Account security still starts setup with the password alone. #41 needs the link only where policy requires MFA. The difference matters (D2).
Fix: write "where MFA is required", and state that Account security leads to `link_required` when the API answers `mfa_enrolment_link_required`.

### F5 (Low): states that do not match the backend
- `security.html` view `enabled_after_reset` shows "On" and "required because an administrator reset it". In #41 the reset flag is cleared when the member enrols again, so that state cannot occur, and a member whose role does not need MFA could then turn it off. Either remove the state or ask backend to keep the requirement. The SOW does not decide this; I do not choose.
- The Team verification error list omits `permission_denied` (an administrator demoted while the page is open).
- The one-time link flow omits `account_locked`. In #41 a wrong link counts toward the lockout, so a member who opens a colleague's link several times can be locked.
- `err.member_not_found` says the person is "no longer in your organisation". The API answers the same for an id that never existed or belongs to another tenant. This is no leak, but "There is no such member in your organisation" is accurate.

### F6 (Informational): smaller points
- The create-link dialog does not mention the audit log, while the reset dialog does. The event exists in #41; the same line would deter misuse.
- "Cancel and keep the current app" has no server call: the unconfirmed secret stays valid for up to 15 minutes. The current app is unaffected, so the copy is true. Do not claim that the attempt was deleted.
- The mockups convert quantities with JavaScript numbers (`app.js` `isQty`, `readsAs`, `validate`). That is acceptable in a mockup; it must not be copied into the app. Trim trailing zeros on the string, and only after the decimal point.
- A negative number in a sale or purchase is `val.decimal_format` in `flows.md` but `min_value` to `val.positive_number` in N23 and the mockup. Both refuse it. Align the text.
- `docs/backlog.csv` (S2-26) still says MFA for administrators is undecided. Note for `scrum-master`.

## What later PRs must enforce

Not required of this design PR. I will check these in the reviews of the PRs named.

### D1 (High if released without it): MFA for administrators. Owner: `backend-dev`, PR #41 or a change that lands before the page or endpoints are released
The design says "Administrators always have two-step verification (Q26), so there is no password-only path". At `11255eb` that is not so: `member_views.py` runs the step-up only `if mfa.is_enabled(admin)`, the policy has no administrator reason, and the PR text lists the question as open. With an administrator's password alone, an attacker could reset an approver's MFA and receive the new link.
Required: the administrator role requires MFA in `policy_for`; `required_reason` can say so with a code agreed with the design (N19 proposes `role_admin`, while the backend has one value, `role`, for the approver); both member endpoints always demand a fresh step-up and refuse an administrator without MFA; tests for both, including an administrator session that predates the rule.

### D2 (Medium): enrolment by choice before a promotion. Owner: `backend-dev`, and a human decision
Someone who knows a buyer's password can enrol their own authenticator without a link. If that buyer is later made approver or administrator, the attacker holds the accepted second factor, which is the attack F3 of S2-02 describes. #41 records it as a known limit. Options: require a link-backed enrolment when a member is promoted (reset the credential if it was not enrolled with a link); warn the promoting administrator; or accept the risk. I recommend the first. The human decides.

### D3: backend conditions (#41 and the N25 list)
- The link is bound to one user and one tenant, stored only as a hash, used once, expires, is replaced by a newer one, and ends on enrolment and deactivation. The enrolment confirmation checks it again.
- The member list is admin only, tenant-scoped, in the cross-tenant harness, and never returns the link or its hash. Another tenant's membership id answers like an unknown one.
- The self-action refusal, step-up, password and lockout are enforced on the server, whatever the UI shows.
- Reset removes the credential and codes, ends the sessions and issues the link in one transaction, and audits it. Creating a link is audited, and so is every use of the operator command.
- No link, token, secret or code in logs, audit payloads or error reports; `no-store` on every response that carries one (F2).

### D4: frontend conditions (S2-26 screens)
- Test that the token is gone from the address bar and history before any other request, and never reaches local or session storage, logs or the error tracker.
- Keep `enrolment_url`, the setup key, recovery codes and passwords in component state only, and clear them on close, cancel, logout and navigation.
- Open the link flow as a fresh sign-in, even when another account is signed in on that browser.
- Render emails and server messages as text, never as HTML.

### D5: import engine (S2-05)
The fixed "point only" rule satisfies the S2-21 separator requirement for "1.234,5" and "12,5", which are refused. It cannot detect "1.500" meant as fifteen hundred: that is a valid 1.5, and a file has no read-back line. Show parsed quantities with their unit in the preview, and consider a visible notice for cells with exactly three decimals. Read Excel numbers without introducing float noise, and refuse rather than round.

### D6: open items, not new
- A second administrator to reset an approver was optional in S2-02 F4. It is neither designed nor listed in `open-questions.md`; #41 asks the owner.
- Tell the member by email about a reset, replacement or recovery-code use, once an email provider exists (S2-02 F9).
- Support needs a written identity check and a runbook for the operator command, since two screens send sole administrators there. Owner: `infra`, with the human.

## Note on the approvals

`APPROVALS.md` and Q26 quote the owner's messages of 2026-12-26. I cannot verify chat messages from the repository. The owner's merge of this PR confirms them under the rule recorded on 2026-12-23.
