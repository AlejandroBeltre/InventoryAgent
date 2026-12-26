# Security review: S2-33 member two-step screens (one-time link, replace authenticator, account security)

- Task: S2-33 (Security-critical, frontend), FR-A4.
- Branch: `claude/project-thread-e4xnvv`, head `8d3aeaa`, built on PR 44 (reviewed in `S2-08-review.md`). Reviewed 2026-12-26.
- Scope: `git diff origin/pr44 HEAD -- frontend`, without the generated `src/api/schema.d.ts`. I also read the code it relies on (`client.ts`, `AuthContext.tsx`, `useLoad.ts`, `SessionExpiredDialog.tsx`) and the backend's enrolment authentication.
- Checked against `docs/design/flows.md` and section D4 of `S2-26-design-review.md`. Both designs are Approved in `APPROVALS.md`.
- Checks I ran, in a copy outside the repository: 427 frontend tests pass and the type check passes. I also wrote three throwaway probe tests; they confirm F1, F2 and F3. I did not run ESLint, a new build or the browser flows, and rely on the coordinator's report for those.

## Verdict: APPROVED for security (no finding blocks the merge)

I found no way for the token, setup key, recovery codes or a password to reach storage, a log, a request URL or another account.

Two findings are defects in behaviour rather than openings for an attacker, but the task is not Done with them: **F1** (an expired sign-in step has no way forward against the real API) and **F2** (new recovery codes can disappear before the member saves them). I recommend fixing F1, F2 and F3 in this PR; each is small.

## Section D4 and the flows

| Condition | Result |
|---|---|
| Token removed before any other script or request | **Yes when the link is opened normally.** `linkToken.ts` has no imports and is the first import of `main.tsx`. In the existing `dist` bundle it runs before React and the router. `replaceState` leaves no session history entry with the token. **Not when a link is pasted into a tab that already shows the page:** F3. |
| Never in storage, logs or request URLs | Yes. Only the theme and the language are stored. There is no `console` call. The token travels only in the body of `enroll/begin`. |
| Secrets, codes and passwords in component state only | Yes. The password is cleared once accepted, on errors and on cancel. The setup key is cleared after confirmation. All of it goes when the page unmounts. See N1 for the change-password form. |
| Cleared on logout and navigation | Yes. The signed-in pages redirect to login and unmount. They are keyed by user and organisation, so a change of user drops them. |
| Fresh sign-in when another account is signed in | Yes. The page never shows or uses the existing session. A stopped login uses its own challenge as the credential, so the other account's token is never sent with it. See N2. |
| Server text rendered as text | Yes. No HTML sink. The `otpauth://` address is shown as text, not as a link. |
| One message for every link that does not work | Yes. |
| No third-party request | Yes. The QR code is drawn as SVG in the browser. |

**The `bearer` option** (`client.ts:347`) sends only the given credential and never refreshes or retries, so a refused challenge cannot fall back to another account's session.

## The known choices

- **Token kept in memory until the member leaves the page: accepted.** It is useless without the member's password, works once and expires within 24 hours. The purpose, starting again with the same link, does not work yet: F1.
- **Sign-in button waits for the boot refresh: accepted.** It avoids the old account's refresh answer replacing the new cookie. Anything left of that race is caught by the owner check, which reloads the page.
- **Another tab's logout closes the page only after this page signed the member in: accepted.** Before that, the logout belongs to a different session. The challenge is not affected by it.
- **Creating codes and turning MFA off are included: accepted.** They are on the approved screen, and the server requires a fresh proof for both and refuses to turn MFA off where policy requires it.
- **Change password reopens the form after a step-up: accepted.** The request is sent again only after a successful step-up, and the client refuses to send it if the session changed.

**Dependency.** `qrcode.react` 4.2.0 is ISC and bundles an MIT generator. It has no runtime dependencies, and I found no network call, storage access or `eval` in it. Both licences are permissive. List it in the PR.

## Findings

### F1 (Medium, functional; fails closed). An expired sign-in step is not recognised, so the member is stuck. Fix before the task is Done.

Files: `frontend/src/mfa/SetupFlow.tsx:28-39` and `:240-272`; the answer comes from `backend/accounts/authentication.py:66-71`.

The flow stops and offers "Sign in again" for `mfa_challenge_expired` and `mfa_challenge_invalid`. The enrolment endpoints do not answer that way. Their authenticator first tries the credential as an access token, fails on its type, and reports `token_invalid` for an expired challenge. The screen then shows "Your session has expired. Sign in again." with no button to do so. On the code step there is only Back. Leaving the page forgets the token, so the member must open the link again.

The challenge lives 5 minutes, and installing an authenticator app can easily take longer. The existing test passes because its mock returns `mfa_challenge_expired`. My probe with `token_invalid` found no way to sign in again.

Required fix (frontend-dev): when the flow runs on a challenge, treat every 401 from begin and confirm as an expired sign-in step. Do it where the challenge is known (for example in `MfaSetupPage`), because in the signed-in flow the same codes mean that the session ended. Change the test to use `token_invalid`, for begin and for confirm. Changing the backend code instead would also work, but that is an API contract change for `backend-dev`.

### F2 (Medium, availability). New recovery codes disappear when the status cannot be reloaded. Fix before the task is Done.

File: `frontend/src/pages/AccountSecurityPage.tsx:34-40` and `:57-69`.

After creating codes, the page stores them in `SecurityCard` and reloads the status. If that reload fails (network, 429, 500), the page replaces the card with the error banner and the codes are gone. By then the server has already ended the old set. The member has no valid recovery code and, after Retry, sees "10 codes left". A member who got in with a recovery code because the phone is lost would need an administrator's reset. My probe with a 500 on the reload confirms the loss.

Also, if a second attempt to create codes fails after the server processed it, the previous codes stay on screen although they no longer work.

Required fix (frontend-dev): keep the card, with its codes, mounted when a reload fails, and show the error next to it. Clear the shown codes before asking for new ones. Add a test for each.

### F3 (Low). A link pasted into the open page is visible to other scripts before it is removed.

File: `frontend/src/mfa/linkToken.ts:54-56`.

When only the fragment changes, the browser fires `popstate` before `hashchange`. The module listens only to `hashchange`, so the router reads and keeps the full location first, and so would any script listening to `popstate`. My probe saw the token there. Nothing leaks today: the router does not write it anywhere, and no error tracker exists. Error trackers commonly record navigation addresses, so this would become a leak when one is added (NFR-9).

Required fix (frontend-dev, before any error tracker or analytics is added): register the same function for `popstate` as well. The module runs first, so its listener runs first. I tried this in my copy and the probe passed. Add the test.

### Notes (Info)

- **N1.** In `ChangePasswordPage`, cancelling the step-up dialog keeps the three passwords in the form. The form is still open in front of the member, so I accept it. They are gone when the page is left.
- **N2.** If another account is signed in on this browser and its session ends while the member is on the link page, the session-expired dialog for that account opens on top. It shows that account's email and cannot be dismissed. Do not show it on `/mfa-setup` until this page has signed the member in.
- **N3.** A sign-in as someone else in another tab reloads the page. During the last step this loses the codes on screen. The member can create new ones from Account security.
- **N4.** If the proof goes stale between the step-up and the action, creating codes or turning MFA off shows an error instead of opening the step-up again, as `flows.md` asks. It is safe.
- **N5.** The browser's own history, or its sync, may still record the address as first opened. A page cannot prevent that, and the password and single use limit the harm.

## For other owners

- **infra:** the web image still runs the Vite dev server, whose own scripts load before the application. The "first script" guarantee holds only for a production build, so the static image with a CSP (S2-07 F5) is needed before real links are issued. Any error tracker must be imported after `linkToken`, and must strip fragments and not record request bodies.

## Required before merge

Nothing for security.

- **Before S2-33 is Done:** F1 and F2, recommended in this PR.
- **Before an error tracker or analytics:** F3, recommended in this PR.
- **Follow-up:** N2 and N4.

## Status

APPROVED at `8d3aeaa`. If F1 to F3 are fixed in this PR, I need to re-review only that change. PR 44 must be merged first or together with this one. The human line-by-line review for Security-critical PRs still applies.

---

# Re-review 1: commit `06598ac` (2026-12-26)

Scope: the frontend changes of `06598ac` ("S2-33: fix the security review findings"), read in full. Branch head is `77f898c`; the merge after the fix did not change the reviewed files (`src/mfa`, `src/pages`, `src/auth`, `src/api/client.ts`, `src/api/mfa.ts`, `src/main.tsx`, `src/routes.tsx`).

Checks I ran, on a copy of `77f898c` outside the repo: `tsc --noEmit` passes; Vitest 432 passed, 0 failed. I did not run ESLint, the build or a real browser; the coordinator reports ESLint and the build as passing.

## Verdict

**APPROVED for security. The PR is not blocked.** F1, F2 and F3 are fixed, and no new finding needs a fix.

## Status of the findings

| Finding | Status | Evidence |
|---|---|---|
| F1: no way back when the challenge expires with `token_invalid` | Fixed | `SetupFlow.tsx`, `run`: with `onChallenge`, any 401 stops the flow and offers "Sign in again" with the same link. `MfaSetupPage.tsx` sets it only for the stopped login, so a signed-in 401 keeps its session handling. Tested at begin and at confirm. |
| F2: new recovery codes lost when the status reload fails | Fixed | `AccountSecurityPage.tsx`: the card stays mounted while earlier data exists, and `useLoad` keeps that data on an error. The old codes are cleared before a new set is requested. Tested. |
| F3: the router could see the token of a pasted link | Fixed | `linkToken.ts` also captures on `popstate`, registered before the router's listener because the module is imported first. Tested with a stand-in listener, not in a real browser. |
| Stale proof before an action (note) | Fixed | `step_up_required` reopens the step-up. Turning off then needs its confirmation again; it is never repeated automatically. The regenerate path is tested; the turn-off path was checked by reading only. |
| Session-expired dialog over the link page (note) | Open, Info | Not changed. The coordinator says it is listed in the PR. |

## Notes (Info, no fix required)

- The "sign in again" screen shows the code `mfa_challenge_expired` even when the API answered `token_invalid`. Support should know that the code on screen can differ from the one in the API logs.
- If the reload fails after MFA was turned off, the card can still show the earlier "On" status, below the load error. The server state is correct and Retry updates the card.
- The changed tests are not weakened: the expired-challenge test now covers three cases instead of one, and the others are new.

## Still needed outside this review

- The human's line-by-line review, as for every Security-critical PR.
- The static production web image with a CSP before real enrolment links are issued.

---

# Re-review 2: commit `09663fa` (2026-12-26)

Scope: `09663fa` ("S2-33: a cancelled step-up never runs the action"), read in full, plus a search of the S2-33 screens for other cancelled actions that still take effect.

Checks I ran, on a copy of `09663fa` outside the repo: `tsc` passes; Vitest 435 passed, 0 failed; ESLint passes on `src/mfa`, `src/components` and `src/pages`. With the two source files put back to the previous commit, exactly the three new tests fail. I also wrote five throwaway probe tests for F4 and F5 (deleted afterwards). I did not run the build or a real browser.

## Verdict

**The commit is APPROVED. The PR is not blocked, but F4 must be fixed before S2-33 is Done.** The search found the same problem in two more places: F4 and F5.

## The commit

- `StepUpDialog.tsx`: correct. Cancel, Esc and unmount all mark the dialog closed, and a late success or error is then ignored. This also covers its use in `SetupFlow` and `ChangePasswordPage`.
- `SetupFlow.tsx`: correct. Cancel and Back check the `running` ref, not only the rendered `busy`, so there is no gap before a render. The guard ends with the request, on success or error.

## Findings

### F4 (Medium): MFA is turned off after the member cancels

`frontend/src/pages/AccountSecurityPage.tsx:186` (`onCancel` of the turn-off `ConfirmDialog`). Cancel and Esc still close the dialog while the disable request runs. Confirmed by probes:

- the request completes, so MFA is off although the last thing the member did was Cancel. The "Two-step verification is off" message does appear, which limits the harm;
- if the late answer is `step_up_required`, the step-up dialog opens again for the cancelled action. Nothing is turned off without a new code and a new confirmation.

Required fix: ignore Cancel and Esc while the request runs, as in `SetupFlow`, and show Cancel as `aria-disabled`. Add delayed-answer tests for Cancel and Esc.

### F5 (Low): "Back to sign in" does not stop a sign-in that is being checked

`frontend/src/components/MfaCodeForm.tsx:87` (`onBack`), used by `MfaSetupPage.tsx:64` and `LoginPage.tsx:67`. If the member goes back while the code is checked, a late success still signs them in and leaves the sign-in form. Confirmed by probes on both pages. The code was valid, so this bypasses nothing, but someone going back to use another account ends up in the first one. `SessionExpiredDialog.tsx:65` uses the same form; I did not probe it.

The component is older than S2-33, so this can be fixed here or in its own task. Recommended fix: Back does nothing while the request runs. Ignoring only `onSignedIn` is not enough, because `completeMfa` has already started the session.

## Notes (Info, no fix required)

- `ChangePasswordPage.tsx`: its Cancel is a link. Leaving while the request runs still changes the password, and the member sees no confirmation. The link is older than S2-33.
- Browser Back or closing the tab during a confirm can still lose the new recovery codes. No in-page guard fully prevents this; the member can create new codes with a step-up from the new app.
- A step-up cancelled after the code was sent may still count on the server for its validity window. The screens ask again for every action, so nothing runs by itself.
- Creating new recovery codes has no cancel once it has started; the other actions on the card are refused while it runs.
- `ConfirmDialog` is shared. Its other uses, outside S2-33, were not checked for the same problem.

## Status

Only the F4 fix (and F5, if fixed here) needs a re-review. The human's line-by-line review still applies.

---

# Re-review 3: commit `06c3f03` (2026-12-26)

Scope: `06c3f03` ("S2-33: do not offer Cancel or Back while a request runs"), read in full, with the three users of `ConfirmDialog` and the three users of `MfaCodeForm`.

Checks I ran, on a copy of `06c3f03` outside the repo: `tsc`, ESLint on `src` and the build pass; Vitest 438 passed, 0 failed. With the two components put back to the previous commit, exactly the three new tests fail. I also ran the built app in Chromium 159 with a mocked API and delayed answers. No other browser was tested.

## Verdict

**APPROVED for security. The PR is not blocked. F4 and F5 are fixed.** The browser check found one new Low finding, F6. This commit makes it reachable, so it should be fixed in this PR before S2-33 is Done.

## Status of the findings

| Finding | Status | Evidence |
|---|---|---|
| F4: MFA turned off after Cancel | Fixed | `ConfirmDialog.tsx` ignores Cancel and Esc while `busy`, and Cancel is `aria-disabled`. After an error, Cancel works again. The exception is a second Esc in Chromium: see F6. |
| F5: Back during a sign-in code check | Fixed | `MfaCodeForm.tsx` ignores Back while `busy`. This also covers `SessionExpiredDialog`, which uses the same button (read, not tested there). |

## Other users of `ConfirmDialog`

- `ListScreen.tsx:330` passes `busy` correctly: it is set for the whole request and cleared in `finally`. It gains the same protection for deactivation, but is also affected by F6.
- `RecordScreen.tsx:150` does not pass `busy`. That is right for this dialog: "Discard" sends no request, so its behaviour is unchanged.

## F6 (Low): a second Esc hides the dialog, and then the failure

`frontend/src/components/Dialog.tsx`, `onCancel`. Chromium lets a page refuse the first Esc on a modal, but closes the modal itself on the next one. React still considers the dialog open. jsdom does not show this, so the tests pass. Before this commit the first Esc closed the confirmation properly. Confirmed in the browser:

- Turn off MFA, or deactivate a supplier, then press Esc twice while the request runs: the dialog disappears. If the request fails, no error is visible, because the page shows it only inside the dialog. This breaks the loud-failure rule (CLAUDE.md, rule 3).
- On the list, the next click on Deactivate then shows no dialog at all.
- The same flaw, older than S2-33, lets two Esc presses dismiss the session-expired dialog, which should not be dismissible. The page underneath becomes usable again, but the session is over, so this gives no access to the API.

Required fix, in `Dialog.tsx`: the browser must never close the dialog by itself. I tried handling the Escape `keydown` there (`preventDefault`, then `onClose` unless `sticky`), in my copy only. All three cases were then correct in Chromium and the 438 tests still passed. The owning agent should also consider close requests that send no `keydown`, such as the Android back gesture; I did not test those. Add a test that Escape's `keydown` is prevented.

## Notes (Info, no fix required)

- `RecordScreen.tsx`: a member can choose "Discard" while a save is running, and the save still completes. The "saved" message appears. This is older than S2-33.
- Requests other than the token refresh have no timeout in the client, so a request that never answers keeps the confirmation open until the page is reloaded.
- The notes of re-review 2 are unchanged.

## Status

Only the F6 fix needs a re-review. The human's line-by-line review still applies.

---

# Re-review 4: commit `e27355f` (2026-12-26)

Scope: `e27355f` ("S2-33: the browser never closes a dialog by itself"), read in full. Branch head is `5b46033`, a merge of main that does not change `src/components`, `src/mfa`, `src/shell` or `src/data`.

Checks I ran, on a copy of `5b46033` outside the repo: `tsc`, ESLint on `src` and the build pass; Vitest 442 passed, 0 failed. I also ran the built app in Chromium with a mocked API and delayed answers.

## Verdict

**APPROVED for security. The PR is not blocked. F6 is fixed, and no finding of this review that needs a fix is open.**

## F6: fixed

`Dialog.tsx` prevents the Escape `keydown` and then asks the owner, unless the dialog is sticky. If the browser closes the dialog anyway, the `close` handler shows it again and then asks the owner. An owner that is busy keeps it open.

I tried three ways to close each dialog in Chromium: four quick Esc presses, Esc with the focus removed from the dialog, and repeated native `close()` calls, which stand in for a browser close such as a back gesture.

| Dialog | Result, the same for all three ways |
|---|---|
| Idle confirmation | Closes, opens again on the next click, and Cancel works |
| Busy confirmation (list, turn off MFA) | Stays open; the error is visible after a 500 |
| Step-up while its code is checked | Closes; a late success sends no action request |
| Session expired | Stays open |

There were no page errors, so closing by the owner does not trigger the "show again" path.

The new tests cover the prevented key and the simulated browser close, for normal and sticky dialogs.

## Not tested

- The Android back gesture itself, and browsers other than Chromium.

## Status

No further security re-review is needed unless the code changes. The Info notes of the earlier sections are unchanged. Still needed: the human's line-by-line review, and the static production web image with a CSP before real enrolment links are issued.
