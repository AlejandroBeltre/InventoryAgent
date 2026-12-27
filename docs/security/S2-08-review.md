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

---

# Re-review, 2026-12-26

- Reviewed: commit `8516845`. The merge `be626ac` brings only documentation from `main`.
- Checks run by the reviewer, in a copy outside the repository: 395 frontend tests pass, type check and lint pass; the sequences from the first review were repeated and extended through the real `AuthProvider` with a mocked API; 13 guards were removed one at a time to see whether a test in the repository fails.

## Verdict: APPROVED

F1, F2 and F3 are fixed. Two Low findings (F5, F6) are open and do not block; both are small and are best closed in this PR.

## Status of the first findings

| Finding | Status | Evidence |
|---|---|---|
| F1 pending write retried as the next user | Fixed | The late 401 and the request queued for the Web Lock are both rejected with `identity_changed`. No second POST; the new user's token stays |
| F2 password change | Fixed | A late answer stores no token, after a logout and after another sign-in |
| F2 `/me` answers | Fixed | A late answer is refused by the epoch, and the reducer ignores another user |
| F2 boot | Fixed | A login that completes during a boot wins, whether the boot is waiting on `/me`, on a successful refresh or on a refused one |
| F2 `stateRef` gap | Fixed | The owner is set together with the token, not in an effect |
| F3 silent save during a quiet check | Fixed | The dialog opens, and signing in again closes it |
| F4 trim | Fixed | Spaces are now refused with a message |
| F4 `fl_oz` copy | Open, owner | No approval of the new words found in the design documents. The owner merging the PR counts as approval under `APPROVALS.md` |

## Problems looked for in the rewrite

- **Lost dialog or stuck state:** none found. A loss found by a quiet call is reported by its caller or by the next ordinary call.
- **Owner stale or null:** the owner is kept while the session-expired dialog is open, so a sign-in as another user in a second tab still reloads this one (tested). After a boot whose `/me` is refused, the owner stays set on the login page; the worst case is one extra reload. The owner is null only when nobody is signed in, or if the server left the user out of a refresh answer, which the API contract does not allow.
- **`inflight` across epochs:** cleared when the epoch changes, and an old refresh cannot clear a newer one. An answer from an older epoch neither stores a token nor ends the new session.

## New findings

### F5 (Low, open, not blocking). A login that completes over another user's session keeps that user's page

`frontend/src/api/auth.ts:79-87` (`finishSignIn` accepts the answer whatever happened meanwhile), `frontend/src/routes.tsx:45-51` (the data area is not tied to the user).

Reproduced: a login as A is in flight; another tab signs in as B; this tab boots into B's session and shows B's items; then A's login answers. The token and the user become A, but B's rows stay on screen and no new list is requested, even when B is in another tenant.

By reading, a form B had open would stay too, and saving it would send its contents as A. Token and displayed user agree, so this is not the F1 or F2 mismatch. It needs two sign-ins as different users in one browser within one login round trip.

Fix: give the data area a React key of the user id, so a change of user always starts from an empty page. Add a test.

### F6 (Low, open, not blocking). Some guards have no test

Removing each of these leaves the repository's tests green:

| Guard | Effect of removing it |
|---|---|
| `AuthContext.tsx:130` sign-in check in `boot` | Real: a finished login is replaced by the login page. The reviewer's tests fail without it. The first review asked for this test |
| `recordForm.ts:131` message for `identity_changed` | A save can fail with no message |
| `client.ts:91` clearing `inflight` | By reading: the next user's request could fail because of the old refresh |
| `client.ts:281` epoch check after the lock, `AuthContext.tsx:194` `forgetSession` | No wrong token or write: other checks catch it. An extra refresh or reload is possible |

The first `sameSession()` after a 401 (`client.ts:369`) is also not tested alone, but the check at `:371` covers it.

The other seven guards each fail at least one test when removed: the session check in `apiRequest`, the epoch checks in `performRefresh`, `changePassword` and `fetchMe`, the owner comparison, the reducer check, and the loss report for a request sharing a quiet refresh.

Fix: add tests for at least the first two rows.

### F7 (Info). A late successful save can move the next user's page

By reading: if A's save succeeds after A logged out and B signed in, the save is correctly recorded as A's, but its completion handler may still navigate B to the list. No data is written as B.

## Not verified

The races were tested with a mocked API only, not in a browser with real cookies and Web Locks. Playwright coverage remains on the S2-07 list of later tasks.

---

# Third pass, 2026-12-26

- Reviewed: the diff of commit `5c1d031` only.
- Checks run by the reviewer, in a copy outside the repository: 402 frontend tests pass, type check and lint pass. Each of the seven guards was removed one at a time; exactly one test failed each time (`src/api`, `src/auth` and `src/data` tests).

| Finding | Status | Evidence |
|---|---|---|
| F5 page kept after a user change | Fixed | `routes.tsx:50-52` keys the data area by user id and tenant id, so lists, forms and toasts are dropped. The test uses two tenants. Signing in again as the same user keeps the key, so an unsaved form survives |
| F6 guards without a test | Fixed | All five now have a test, including the sign-in check in `boot` |
| F7 late save moves the next user's page | Fixed | `useSaved` navigates only while the form is mounted. The "saved" message still shows if the same user moved to another page |

No new findings. `/change-password` is outside the keyed area. It shows no tenant data, and the server checks the current password of the user whose token is sent, so no change is required.

Still open, not blocking: the owner's approval of the new `fl_oz` copy (first review, F4), and browser coverage of the races, which remain tested with a mocked API only.

## Final verdict for `5c1d031`: APPROVED

---

# Part 2, 2026-12-26: supplier parts, sales, purchases and stock

- Reviewed: commit `9aedee5` on `claude/project-thread-28sej1` against `origin/main` (`9b75539`).
- Checks run by the reviewer, in a copy outside the repository: the full backend suite on a throwaway PostgreSQL 16 (2544 passed, 4 skipped), 468 frontend tests, type check and lint. Throwaway tests were added for the points below; those of the frontend use a mocked API, not a browser.

## Verdict for `9aedee5`: APPROVED (current HEAD: see "Part 2, re-review" below)

No Critical, High or Medium findings. Nothing found lets data cross a tenant, be written under another user, or be saved with a value the user did not enter. Four Low findings are open and do not block. G1 and G2 concern lost input and a save failure that is not shown, and are best fixed in this PR.

## Findings

### G1 (Low, fixed in `e02e89f`). A late answer in the supplier part dialog closes the next dialog

`frontend/src/data/ItemParts.tsx:109-113` (`onSaved` always calls `setEditing(null)`).

Reproduced: save part A with a slow answer, cancel and discard, open part B and type. When A's save succeeds, B's dialog closes and its text is lost without a question. This is the first review's F7 again: `useSaved` has the "still on screen" check, but the dialog does not use it.

Related, `ItemParts.tsx:52-57`: the dialog is drawn inside the table. If the reload after one save fails while another dialog is open, that dialog and its text disappear (reproduced). An error banner is shown, but nothing says the text is gone.

Fix: close only the dialog that made the save, and draw the dialog outside `table()` so a failed reload cannot remove it. Add a test for each.

### G2 (Low, fixed in `e02e89f`). A failed save is not shown when the user has left the form

`frontend/src/data/recordForm.ts:150-164`, used by every form of the data screens and by the part dialog.

Reproduced: press Save on an item, open another page from the menu, and the save then fails with a 500. No banner and no message appear. A successful late save does show "saved", so only the failure is silent. This goes against rule 3 (loud failure). The code was already there in part 1 and the earlier passes missed it; this PR extends it to six more forms.

Fix: when the form is no longer mounted, report the failure where the user is now, for example in the same area as the toasts, naming the record. New words need design copy in both languages. Add a test.

### G3 (Low, fixed in `e02e89f`). A choice list can miss a row without saying so

`frontend/src/api/query.ts:42-54` (`allPages`).

The comment says a select never silently lacks rows. Reproduced on the function: with 201 rows, if one row leaves the filter between page 1 and page 2 (a colleague deactivates an item), the next row shifts to a page already read and is missing from the result. No wrong data is saved; the user cannot find an item that exists until the form is opened again.

Fix: compare the number of rows collected with the latest `count`, and read again or fail when they differ.

### G4 (Low, fixed in `e02e89f`). A supplier id in the URL is converted before the server sees it

`frontend/src/data/PartsPage.tsx:27-29`.

`Number(...)` turns `?supplier=1e1` into `supplier=10`. The list is filtered by supplier 10 while the filter box shows no choice. The comment above it says the server refuses such a value. The server only ever returns the caller's own tenant, so this is a misleading display, not an exposure.

Fix: send the text as it is, as the item unit filter does.

### G5 (Info). Test coverage and load

- `test_overview_never_shows_another_tenants_count` stays green when the tenant filter is removed from the subquery, because the item id already separates the tenants. The change is caught by `test_no_unscoped_call_sites_outside_allowlist`. A test that forces a foreign item id in SQL, like the reviewer's below, would prove the filter directly.
- Opening a form reads every item and supplier, 100 per request. For large catalogs this is many requests per form. A server-side search field would remove both this and G3.

## Answers to the review questions

**Tenant isolation of `stock-overview`: holds.** The generated SQL filters by tenant three times: on the items and in each of the two subqueries on stock counts. The reviewer forced a count of tenant B onto an item of tenant A by raw SQL; the overview of A still showed no count. The endpoint requires a role with view permission, refuses unknown parameters, and has no write method (405).

**Harness: complete for this PR.** `history:stockoverview-list` is the only new route. It is registered as read-only with a reason and with stock counts included in the snapshot. The `received` filter only narrows an already scoped list, and `item_stock_unit` comes from the row's own item and is read-only.

| Question | Result |
|---|---|
| Approve or delete | None. The screens only list, read, create and patch catalog and history records. No delete or approval call exists |
| Decimal text | Holds. Quantities, costs and prices are checked as text, sent as typed, and never become a float in a request. Only ids and whole lead-time days become numbers. Totals use integer arithmetic and are display only |
| Silent correction | None in saved data. Extra decimals are refused, a half-typed date is refused, and a supplier part that no longer matches the item is reported, not cleared. The URL case is G4 |
| Loud failures | Failed loads show an error, never an empty list, and a missing count is shown as "no count", not zero. Exceptions: G2 and G3 |
| Server text | Rendered as text only. No raw HTML, and record names are not interpreted as message patterns |
| Roles | Hiding is cosmetic. Reads require the view permission and writes require `EDIT_DATA` on the server; the backend tests check every history route |
| URL parameters | Tab, sort, status and page size are matched against fixed lists, ids must be plain positive integers, and other values are encoded and judged by the server. Tried with `constructor`, `toString`, `__proto__` and markup: no effect |

**Session guards (F5 to F7).** `client.ts`, `auth.ts` and `AuthContext.tsx` are unchanged.
- F5 holds: all new pages and the part dialog are inside the area keyed by user and tenant, so a user change drops them.
- F6 holds: the message for a changed session is unchanged in the shared form code, which the dialog also uses.
- F7 holds for every page form. The part dialog has the related gap described in G1, for the same user only.
- When the session expires during a dialog save, the sign-in dialog opens on top and the typed text is kept (tested).

**Dependencies:** none added.

## Still open from part 1

The owner's confirmation of the `fl_oz` words, now recorded as awaiting confirmation in `APPROVALS.md`.

## Part 2, re-review, 2026-12-26

- Reviewed: the changes of `e02e89f`, at HEAD `0a86cc5`. HEAD is a merge of `main` and is identical to the automatic merge of its two parents. What it brings from `main` (S2-23, S2-30) was not reviewed here.
- Checks run by the reviewer, in a copy outside the repository: 475 frontend tests, type check and lint pass. Each fix was undone one at a time (five changes) and at least one test failed each time. The backend suite was not run again; the author's commit changes no backend file.

### Verdict for `0a86cc5`: APPROVED

| Finding | Status | Evidence |
|---|---|---|
| G1 part dialog | Fixed | A late save closes only its own dialog, and a table that fails to reload leaves the open dialog and its text. Both are tested |
| G2 late failure not shown | Fixed | A message appears on the page the user is on. Tested for a refusal and for a lost connection. The wording has one gap, H1 |
| G3 missing row in a choice list | Fixed for the reported case | The list is read again when the count changes and fails visibly after three tries. One rare case remains, H2 |
| G4 supplier id in the URL | Fixed | The text is sent unchanged, so the server refuses what is not an id |
| G5 test coverage and load | Open, Info | No change asked for in this PR |
| `fl_oz` words | Recorded as approved | `APPROVALS.md` quotes the owner's "yes" with a chat message id. The reviewer has no access to that chat and could not check it |

### H1 (Low, new, not blocking). The late failure message can be wrong after a server error

`frontend/src/data/recordForm.ts:155-159`.

Every failure except a lost connection shows "Could not save. Nothing was changed." For a 5xx that is not certain: a gateway timeout (504) can arrive after the save was committed. Reproduced with a 504. The code comment states the right rule, that only a refusal may claim nothing changed, but the check covers only `NetworkError`. A user who believes the message may enter the same sale or purchase twice.

Fix: use `toast.save_failed` only for a 4xx answer, and wording that does not claim the outcome for everything else. If no approved wording fits, design adds it.

### H2 (Info). Remaining limits

- `allPages` still misses a row if, between two pages, one row leaves the list and another enters it, so the count stays the same (reproduced on the function). This is much rarer than G3. A server-side search field would remove it.
- The late message does not name the record and disappears after four seconds. When another dialog is open it is outside that dialog, so by reading it is drawn behind the backdrop and a screen reader may not announce it.
