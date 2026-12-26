# S2-08 security review: items and suppliers screens, generated API types, F7 fix

- Reviewed: commit `1fb379b` on `claude/project-thread-28sej1` against `origin/main` (`aa4c739`), 2026-12-26.
- Scope: frontend only. `schema.d.ts` was not read in full; it is regenerated identically from `backend/openapi.yaml`.
- Checks run by the reviewer: the test suite (387 pass), `npm audit` (0 known vulnerabilities), a comparison of both lockfiles, and six throwaway tests in a copy outside the repository. Those six used a mocked API, not a live backend.

## Verdict: BLOCKED

F1 and F2 must be fixed before merge. The case described in S2-07 F7 (another tab signs in as someone else, then this tab refreshes) is fixed correctly. The rule that review set for the first write screen is not yet met: no request, and no stored token, for a user other than the one on screen. It still breaks when a slow answer from user A's session arrives after a logout and a sign-in as user B in the same tab. The write screens, role gating and dependencies are fine.

These sequences need a slow response and a user change in one tab, so they are unlikely, and an attacker cannot trigger them at will. They block because the result is a write recorded under the wrong person, possibly in another tenant, and the fix is small.

## Findings

### F1 (Medium, blocking). A pending write is retried with the next user's token

`frontend/src/api/client.ts:246-250` (short-circuit), `:313-321` (retry in `apiRequest`).

The identity check is in `performRefresh`. `refreshAccessToken` returns before it when the stored token differs from the one that failed, and `apiRequest` then retries with whatever token is stored.

Reproduced: A sends `POST /api/items/`; A logs out; B signs in; the first call is answered 401 `token_revoked`. The client sends A's body again with B's token, and the call succeeds:

    ok active:8:false [ 'Bearer tA', 'Bearer tB' ]

The item is created and audited as B's. If B belongs to another tenant, A's data lands there. The server cannot detect this, because B's token is valid.

By reading, not reproduced: a request still queued for the Web Lock during the same user change takes the same short-circuit.

Required fix:
1. Bind each authenticated request to the user it was started for. For example, keep the owner's user id with the token in `tokenStore`, and capture it when `apiRequest` starts.
2. Before the first send after a refresh, and before the retry, require the stored token to have the same owner. Otherwise reject without sending. A new sign-in by the same user may still retry.
3. The rejection must not reload the page of the user who is now signed in.
4. Add a test for the sequence above: one POST only, never with B's token.

### F2 (Medium, blocking). A late answer can store another user's token or change the user on screen

Three places apply an answer without checking that the session it belongs to is still the current one:

| Where | Sequence | Reproduced result |
|---|---|---|
| `api/auth.ts:103-109` `changePassword`, through `storeToken` (`:21-24`) | A changes password; logs out; B signs in; the answer arrives | Screen B, stored token A, until the following `/me` answers; then the screen becomes A |
| Same | A changes password, then logs out; the answer arrives | A is signed in again after logging out (the S2-07 F4 rule does not cover this path) |
| `auth/AuthContext.tsx:115-118` `reloadUser`, `:147-159` `verifyIdentity`, and the reducer `:64-65` `user_reloaded` | An identity check for A is pending; A logs out; B signs in; the check answers | Screen A, stored token B, until the next refresh |
| `auth/AuthContext.tsx:120-134` `boot` | A boot is waiting on `/me` as A while a login as B completes | Screen A, stored token B, until the next refresh |

The boot case is reachable when a `signed_in` signal from another tab starts a boot while this tab's login is in flight. In the last two rows every save goes out as B while the page says A. `verifyIdentity` compares the answer with the user captured before the call, not with the user shown when it arrives.

Required fix:
1. Use one session epoch, increased by every login, MFA verify, logout and session loss. `generation` in `client.ts` is not increased by a login today.
2. `changePassword`, `boot`, `reloadUser` and `verifyIdentity` capture it before the call and discard the answer if it changed. Refresh already does this and must also see the login increase.
3. The `user_reloaded` reducer case must ignore an answer when no user is shown or the id differs from `state.user.id`.
4. Add a test for each row of the table.

`stateRef` being updated in an effect (`AuthContext.tsx:136-139`) leaves a short gap after a login in which `shownUserId()` is still null, and a refresh finishing in it skips the owner check. This was not reproduced. The epoch closes it; taking the shown id from the token's owner would too.

### F3 (Low, not blocking). A save can fail with no message while a quiet check runs

`api/client.ts:85-91` (`quietDepth` is global), `data/recordForm.ts:129-132`, `data/useLoad.ts:46`.

While any quiet call is running, a session loss found by an ordinary request is also silenced. The form hides the error because it expects the sign-in dialog. Reproduced at client level: the save fails with `token_revoked`, the token is cleared, and no dialog opens if the quiet `/me` still answers 200. By reading, a list loading in that moment keeps its loading state. The next request does open the dialog. This conflicts with rule 3 (loud failure).

Fix, in this PR or the next S2-08 part: make quietness a property of the call and not of the module, so an ordinary request always reports a lost session.

### F4 (Info). Smaller points

- `data/itemValues.ts:40,53`: spaces around the net content quantity are removed before sending. The value does not change, but the server refuses such spaces and the text fields send them as typed.
- `docs/design/copy/*` changes in this PR: unit keys renamed to the API codes, and new `unit.fl_oz` words. Approved wording is unchanged, but the new words need the owner's approval under `docs/design/APPROVALS.md`.
- `@redocly/openapi-core` declares MIT in its metadata but ships no licence file. No action while it is dev-only.

## Answers to the review questions

**Identity, path by path**

| Path | Result |
|---|---|
| Refresh returns another user | Correct. Token dropped before storing, waiting requests rejected, page reloads |
| Refresh answer without a user | Correct. Refused, old token kept |
| Concurrent requests sharing one refresh | Correct. All rejected on a mismatch |
| Session-expired dialog | Correct. The email is fixed to the user on screen, so the kept form stays with its owner |
| Login and MFA verify | Token and user come from the same answer. Late answers: F2 |
| Boot | F2 |
| Password change | F2 |
| Web Lock short-circuit | F1 |
| `stateRef` in an effect | Short gap, see F2 |

**Does the quiet path show a dead session?** Yes. Both the quiet refresh and the quiet `/me` now open the session-expired dialog, or the login page after a logout elsewhere. A network failure keeps the page. The remaining gap is F3.

**Write screens**
- Role gating only hides or disables controls. The backend requires `EDIT_DATA` for every catalog write, and an unknown role gets no write controls.
- No tenant id is sent. Record ids are validated as positive integers; another tenant's record is the server's 404. A user has at most one membership, so the tenant cannot switch under an open form.
- Server errors are shown, including those with no matching field. A failed load is not shown as an empty list. The exception is F3.
- An edit sends only changed fields, and decimals travel as text.
- Server text is rendered as text. There is no raw HTML insertion, and nothing is logged or put in browser storage by these screens.

**Dependencies**
- 24 packages added, all dev-only, all from the npm registry with integrity hashes, none with install scripts. No existing package changed version.
- Licences: MIT, ISC, Apache-2.0 (`yaml-ast-parser`), Python-2.0 (`argparse`), and MIT or CC0-1.0 (`type-fest`). All permissive; no GPL, LGPL or MPL.
- The npm override only lets `openapi-typescript` use the project's TypeScript 6 instead of its declared 5.x. It affects no other package. An incompatibility would show up in `schema.test.ts`, which regenerates the file and compares it, and fails in CI if the schema is missing.

## To unblock

Fix F1 and F2 with the listed tests, then request a re-review of `client.ts`, `auth.ts`, `tokenStore.ts` and `AuthContext.tsx`.
