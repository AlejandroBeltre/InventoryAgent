# Security review: S2-31 Team verification screen

- Task: S2-31 (Security-critical, frontend), FR-G4, FR-A4.
- Reviewed 2026-12-26: `git diff 4b964f2 f9faf09` (18 frontend files), branch `s2-31-local`, head `f9faf09`. S2-30 and S2-33 are in the base and have their own reviews.
- Also read: `StepUpDialog.tsx`, `Dialog.tsx`, `useLoad.ts`, `useFailure.ts`, `copyText.ts`, `client.ts`, `AuthContext.tsx`, `SessionExpiredDialog.tsx`; `member_views.py`, `member_list.py`, `step_up.py` and the reset and link services.
- Checked against `docs/design/flows.md` "Team verification" and `docs/design/mockups/team.html` (Approved in `APPROVALS.md`).
- Method: reading only. I ran no tests, build or browser. The orderings in F1 are traced from the code, not reproduced.

## Verdict: BLOCKED

**F1** must be fixed before merge: an answer that arrives after Cancel can reopen a dialog the administrator closed, and can switch an open password dialog to a different member. F2 to F5 are Low. Fix them in the same PR if possible; they do not block by themselves.

I found no way for the link or the password to reach storage, a URL, a log, a toast or another account, and no way for a non-administrator to use the screen.

## What holds

| Check | Result |
|---|---|
| Link lifetime | Only in `TeamPage` state. Dropped by Done, Esc, leaving the page and logout. Not in a React key, storage, URL, toast or log. |
| Password lifetime | Only in `MemberActionDialog` state. Cleared on every error; unmounted on success, cancel and step-up. Sent only in the POST body. The exception is F1. |
| Change of user or organisation | The shell is keyed by user and organisation (`routes.tsx`), so everything is dropped. `client.ts` refuses to retry a call under another session. |
| Role gating | The navigation and route need `admin`; an unknown role gets nothing. Other roles send no request. The server enforces `MANAGE_USERS`. A 403 on the list shows Forbidden. |
| Right member, normal path | The request uses the membership id captured with the clicked row, and both dialogs name that email. Sorting, paging or reloading the list does not change it. |
| Double submit | Refused by `busy` and `starting`. |
| Stale row | The server refuses. The dialog shows the text and code, and the list reloads. |
| `step_up_required` | Clears the password, reopens the step-up, then asks for the password again. No automatic resend. |
| 429 | Blocks the button for the time given. Reopening the dialog resets only the display; the server still refuses. |
| Own row, inactive member | No action offered; the server also refuses. |
| Languages | All `team.*`, `nav.*` and new `err.*` keys exist in both, and the security statements mean the same. The reset effects listed match `mfa.admin_reset`. |
| Dependencies | None added. |

## Findings

### F1 (Medium, blocks). Late answers act on a dialog that was cancelled or belongs to another member

Files: `frontend/src/team/TeamPage.tsx:249-272`, `frontend/src/team/MemberDialogs.tsx:54-80`, `frontend/src/components/StepUpDialog.tsx:41-71`.

Cancel and Esc work while a request is in flight. They close the dialog but not the request, and its callbacks still call `setDoing` with the `doing` captured when it was sent. Nothing checks that this is still the current action.

1. **Wrong member.** The administrator submits the step-up for A, cancels while it is slow, and opens B's password dialog (the proof may already be fresh). A's step-up answer arrives and sets `{confirm, A}`. Both dialogs are the same component in the same position with no key, so React keeps the instance and **the password typed for B**. Only the texts change. Pressing Enter now acts on A, possibly a reset that was cancelled. A late `step_up_required` from A's submit also replaces B's dialog with A's flow.
2. **A dead link shown as the new one.** Submit for A, cancel, submit again. If the first answer arrives last, it replaces the second link on screen, although the server has already cancelled the first link.
3. **Cancel that does not cancel.** After Cancel on a reset in flight, the reset may still complete. On success, a link appears unexpectedly. On failure, the error goes to an unmounted dialog and nobody sees it. If the administrator has left the page, a completed reset and its link are lost without a word.

It needs one slow answer, so it is uncommon. But the result can be the removal of an approver's second factor and all their sessions, on a member the administrator had backed out of.

Required fix (frontend-dev):

- Give each started action its own identity. Ignore `onVerified`, `onStepUp` and `onIssued` when it is no longer the current one, and use it as the `key` of the dialogs so that no password passes between members.
- Once the password request is sent, do not let Cancel or Esc close the dialog as if nothing happened. Keep it open until the answer, with a time limit on the request so it cannot trap the administrator (a timeout is then handled as in F2). An issued link must never be dropped silently.
- `StepUpDialog` must not call `onVerified` after it was closed.
- Add tests with a delayed answer: step-up cancelled then answered; step-up for A answered while B's dialog has a password typed; Cancel and Esc during a link or reset request.

### F2 (Low). A lost answer looks like "nothing happened"

Files: `frontend/src/team/MemberDialogs.tsx:21` and `:64-80`; texts `err.network_error`, `err.server_error`.

If the connection drops after the server commits, the reset is done or the earlier link is cancelled. The dialog says only "Could not reach the server", or "Nothing was saved" when a proxy answers 502 or 504. The list is not reloaded, so the row still shows On and Reset, while the member is locked out and waiting for a link. A retry of the reset answers `mfa_not_enabled`, which does not explain it either.

Also, `client.ts` returns `{}` for a 200 with an unreadable body. `formatDateTime(undefined)` then throws and the error page replaces the application.

Required fix (frontend-dev): on `NetworkError`, any 5xx and an answer without `enrolment_url` or a valid `expires_at`, reload the list and say that the outcome is unknown and the member's status must be checked. The new text needs `design`, in both languages. Test each case.

### F3 (Low). The link stays readable after the session ends

File: `frontend/src/team/TeamPage.tsx:272`.

When the session expires, the page stays mounted under the sign-in dialog and its partly transparent backdrop, so an issued link remains on screen and in the page with nobody signed in. If the answer arrives after the session dialog has opened, the link dialog opens **on top of it**. The link still needs the member's password, works once and expires, which limits the harm.

Required fix (frontend-dev): do not render the three dialogs while `state.sessionExpired` is true. Keep an issued link in state so the same administrator sees it again after signing in; a different user already drops it. Test both.

### F4 (Low). A refused copy says nothing

File: `frontend/src/team/MemberDialogs.tsx:171-179`.

When the browser refuses the clipboard, the text is selected but no message appears, and the focus stays on the button. The administrator may press Done and lose the only view of the link, or paste something older from the clipboard to the member.

Required fix (frontend-dev, text from `design` in both languages): show "Could not copy. Select the link and copy it yourself." in the status line, and focus the field before selecting it. Extend the existing copy test.

### F5 (Low). Test gaps

Besides the tests named above, add: `mfa_already_enabled` on create, `network_error` in the dialog, a link on screen when the session expires and when another tab logs out, and Esc on the link dialog. The storage and URL checks should also cover the password.

## Notes (Info, no fix required)

- **N1.** If the list reload after an action answers 403, Forbidden replaces the page and the link goes with it. The administrator has lost the role, so failing closed is acceptable; another administrator can issue a new link.
- **N2.** The search text, usually an email, is in the page URL and so in the browser history, and in the API query string. This is the pattern of all lists. Infra should keep query strings out of long-lived access logs.
- **N3.** `err.account_locked` says "Sign-in is paused", but here it is the password check for sensitive actions that is locked (`mfa_password`). The wording is shared with S2-33; `design` may want a separate text.
- **N4.** The copied link stays in the system clipboard. A page cannot reliably clear it.
- **N5.** A member who must use two-step verification and has started setup shows "Setup started", not "Required", and is found by the "Required, not set up" filter. This matches the mockup.
- **N6 (outside this diff, S2-33).** `AccountSecurityPage` uses the same `StepUpDialog`. A step-up cancelled in flight can still create new recovery codes, which ends the old ones, or open the turn-off confirmation. The `StepUpDialog` part of the F1 fix closes this too; add a test there.

## Re-review

I need the F1 fix and its tests. F2 to F5 can be checked at the same time, or go to a follow-up task recorded in `docs/backlog.csv`.

---

# Re-review: commit `77597e8` (2026-12-26)

- Scope: `git diff f9faf09 77597e8`, without this report.
- Method: reading only. I did not run the tests; that they pass, and that two of the delayed-answer tests fail without the id check, is the coordinator's statement.

## Verdict: APPROVED

F1 is fixed on this screen, and F2 to F5 are addressed. Two Low findings remain (R1, R2). They do not block the merge; record them in `docs/backlog.csv` if they are not fixed in this PR.

| Finding | Result |
|---|---|
| F1 late answers | **Fixed.** Each action has an id. `advance` compares it with the current state inside the state update, so an answer for a closed or replaced action changes nothing. The id is also the dialogs' `key`, so a password never passes to another member. The password dialog ignores Cancel and Esc while its request runs, which also prevents the second send that could show a dead link. The 30 second limit ends the wait and is treated as an unknown outcome. This page is safe with the current `StepUpDialog`; the fix there (PR 49) is still needed for Account security (N6). |
| F2 lost answer | **Fixed.** Network failures, timeouts, 5xx and malformed answers say the outcome is unknown, show the code and reload the list. The answer is validated before it is shown. |
| F3 session end | **Fixed.** No dialog is rendered while the session is expired. The same person gets the link back; a different user or a logout drops it. |
| F4 refused copy | **Fixed.** A message appears, and the field is focused and selected. |
| F5 tests | **Done.** All the listed cases are covered. |

Both new texts exist in Spanish and English with the same meaning, and the design copy matches the locale files. No dependency was added.

## Remaining findings

### R1 (Low). A second Esc may hide the password dialog while its request runs

Files: `frontend/src/components/Dialog.tsx` (`onCancel`), `frontend/src/team/MemberDialogs.tsx` (`close`).

`Dialog` stops Esc only by cancelling the `cancel` event. Chromium does not let a page refuse this repeatedly: a second Esc with no other interaction in between can close the native dialog anyway. React would still consider it open. An issued link would still appear, because it opens a new dialog, but an error or "outcome unknown" would be set on a hidden dialog and nobody would see it. This is from my knowledge of the browser, not tested here, and jsdom cannot show it.

Required fix (frontend-dev, follow-up): in `Dialog`, handle the native `close` event. If the dialog is still mounted and its owner did not close it, open it again. Check in Chromium with Playwright. This also matters for the session-expired dialog, which relies on the same mechanism.

### R2 (Low). An unknown outcome is not shown if the session expires during the request

Files: `frontend/src/team/TeamPage.tsx` (`open`), `frontend/src/team/MemberDialogs.tsx` (`submit`).

Hiding the dialogs on session expiry unmounts the password dialog. If its request then ends without a clear answer, the message is lost, and after signing in the same dialog returns empty, as if nothing had been sent. The list does reload, so the member's state is correct behind it. A successful answer is kept and shown.

The returned dialog also no longer knows that a request is running, so signing in again within the 30 seconds allows a second send under the same id, with the dead-link ordering from F1 as a remote possibility.

Required fix (frontend-dev, follow-up): keep "request running" and the last failure in `TeamPage` with the action, not in the dialog. Test an unclear answer that arrives while the session is expired.

## Notes (Info)

- **N7.** Leaving the page with the browser's Back button during a request still loses the answer. The list shows the member's real state afterwards, and a new link can be created. Accepted.
- **N8.** The two new texts were added to `docs/design/copy/`, which belongs to `design`. Ask `design` to confirm them.
- **N9.** One line in the copy handler of `MemberDialogs.tsx` (`linkRef.current?.select()`) is indented wrongly. Cosmetic.

## Re-review: R1 fix, commit `7dfee76` (2026-12-26)

**APPROVED. R1 is closed.** I checked only the `Dialog.tsx` change, by reading. The Chromium run (still open after four Esc presses, then the link appeared) is the coordinator's.

- A dialog the browser closes by itself is opened again, modal, with its state kept. This also closes the same gap in the session-expired dialog.
- Dialogs that may be dismissed still close on Esc: `cancel` makes the owner unmount them, and React no longer delivers the later `close` event to an unmounted element. An unmounted dialog therefore does not come back. The development-only double mount is safe too, because the dialog is already open when that event arrives.
- Info: reopening puts the dialog on top and lets the browser choose the focus. If Chromium closes two stacked dialogs with one Esc, their order could change. This needs a busy dialog under the session-expired one. The Team dialogs are not rendered then, and the server refuses requests without a session. No fix required.

R2 stays open (Low, does not block). Record it in `docs/backlog.csv`.
