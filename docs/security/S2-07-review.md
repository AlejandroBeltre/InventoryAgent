# Security review: S2-07 React app shell and authentication screens

- PR: #33, branch `task/S2-07-app-shell`, commit `a37d43f`
- Reviewer: security agent (read-only), 2026-12-23
- Scope: `frontend/src/api/`, `frontend/src/auth/`, `frontend/src/pages/`, `frontend/src/routes.tsx`, i18n error mapping, `vite.config.ts`, `frontend/Dockerfile`, `eslint-rules/`, `package-lock.json`, tests.
- Method: read the diff, then `npm ci` and `npm run build` in a scratch worktree, a licence summary from the lockfile, a script against `safeInternalPath`, and a throwaway Vitest file that posted forged BroadcastChannel messages (deleted afterwards). No code was modified in the PR. Not run: a real browser, so Web Locks, BroadcastChannel across real tabs, CSP enforcement and cookie behaviour are judged by reading, not execution.

## Verdict: BLOCKED (one required fix, F1; F2 to be fixed in the same pass)

The token handling is mostly what the S2-01 and S2-02 reviews asked for: access token in module memory only, refresh cookie never read by script, `credentials: "include"` and `X-Auth-Refresh` on the refresh call only, one retry, no logging, logout refreshes first, the reset token is read from the fragment and removed from the address bar, no `innerHTML` anywhere, no source maps, no secret in the bundle. One design choice is not acceptable as built: the cross-tab message carries the access token and every tab adopts it without checking who it belongs to (F1). I reproduced it. The fix is small. Re-review after F1 and F2.

## What was checked and held

| Area | Result |
|---|---|
| Token storage | Only `tokenStore.ts` (module variable). Grep of non-test source: no `localStorage`, `sessionStorage`, `indexedDB`, `document.cookie`, `console.*`, `window.<x> =` writes of tokens. `localStorage` is used only for the language code and theme (`i18n/language.ts:21,30`, `theme/theme.ts`); the language key contains the user id (`inventory.language.user.<id>`), which is not secret. Tokens are not placed in URLs. |
| Cookie and CSRF | `credentials: "include"` appears once (`client.ts:165`, refresh). All other calls use the default (`same-origin`). `X-Auth-Refresh: 1` is sent on refresh (`client.ts:169`). The browser never reads the cookie. Logout is sent without `include`; it is same-origin in the intended deployment so the cookie still goes along (the backend scopes the cookie to `/api/auth/token/`). |
| Retry logic | `apiRequest` (`client.ts:255-279`) refreshes at most once and retries at most once; a second 401 ends the session. No loop. A 401 on the refresh itself calls `reportSessionLost` once. |
| Refresh failure codes | `token_reuse_detected`, `token_revoked`, `mfa_required_relogin`, `token_invalid`, `token_expired`, `refresh_token_missing` all clear memory and open the session-expired dialog (`SESSION_ENDING_CODES`, `errors.ts`). 429 and network failure keep the session. |
| F9 (logout after the access token expired) | `apiRequest` refreshes before the call when the token is expired (`client.ts:261`); an already-dead session is a quiet success (`auth.ts:87-101`). |
| Logout propagation | `endSessionLocally("logout")` broadcasts `session_ended`; other tabs clear memory and go anonymous (tested by me with a forged message and by `crossTab.test.ts`). |
| Reset link | Token read once from `#uid=..&token=..` (`ResetPasswordPage.tsx:23-27`), kept in component state only, and the hash is removed with a `replace` navigation in an effect (line 42-46) before the user can submit. A fragment is never sent in a request or a `Referer`. The token is sent only in the confirm request body. No analytics or third-party scripts exist. |
| XSS surface | No `dangerouslySetInnerHTML`, `innerHTML`, `eval`, `new Function`, `window.open`, `target=_blank` or `location.assign` in non-test source. `interpolation.escapeValue: false` (`i18n/index.ts:33`) is correct only because React escapes text; no `Trans` HTML components are used and no translated string is rendered as HTML. Server `detail` text is shown as a React text node only (`errorText.ts`), so it cannot inject markup. Tenant and user names are rendered as text. |
| Enumeration | The UI maps `invalid_credentials` to one message (`err.login_failed`); the forgot-password page shows the same answer for any well-formed email (per the PR and tests). Lockout text uses `account_locked` for known and unknown accounts alike (the backend does the same). |
| MFA | Code is trimmed (`auth.ts:69`); the challenge lives in component state only (`LoginPage.tsx`, `MfaCodeForm.tsx`), never stored. `mfa_enrollment_required` and `step_up_required` show the server message and code (no screen designed yet). |
| Build output | `npm run build` succeeds. No `.map` files, no inline script in `dist/index.html`, only `import.meta.env.VITE_API_BASE_URL` is read (a URL, not a secret). The bundle contains no key, JWT, or dev secret. The only external URLs in the bundle are documentation links in library error strings and XML namespace URIs. `.env.example` has names only. |
| Dependencies | `package-lock.json` (lockfileVersion 3) is committed; CI and the Dockerfile both use `npm ci`. All 274 entries have an integrity hash and resolve from `registry.npmjs.org`. Production tree licences: MIT (16), Apache-2.0 (2: includes material-symbols), BSD-3-Clause (1: intl-messageformat). No GPL, AGPL, LGPL or unknown licence in production. Dev tree: MIT, ISC, BSD, Apache-2.0, BlueOak, CC0, MIT-0, plus 12 MPL-2.0 packages and 1 CC-BY-4.0 package, all dev-only build or test tooling that is not shipped in the bundle (MPL-2.0 is file-level copyleft; no modification, no distribution of that code). Only `fsevents` (optional, macOS dev) has an install script. No typosquat-looking names. `npm audit` is reported at 0 by the PR. |

## Findings

### F1. The cross-tab message carries the access token and every tab adopts it without checking identity. Severity: Medium. REQUIRED, blocks merge.

Files: `frontend/src/api/crossTab.ts:405-419` (handler), `:384-396` (shape check), `:433-435` (`announceToken`); `frontend/src/api/auth.ts:21-24` (`storeToken` announces on every login and password change); `frontend/src/auth/AuthContext.tsx` (state is never re-derived when a token arrives).

Reproduced with a forged same-origin `BroadcastChannel("inventory-auth")` message `{type:"token", token:"attacker-token", expiresAt: <far future>}`: the tab replaced its token with the attacker's value (the only checks are shape and "expires later than the current one"). A `session_ended` message from the same channel then cleared the session in that tab.

Two distinct problems:

1. Identity confusion in normal use (no attacker needed). Cookies are shared by all tabs, so a different user who signs in in tab B replaces the refresh cookie and broadcasts the new user's access token. Tab A still shows user 1's name, role, tenant and navigation (its `AuthContext` user is unchanged) while every request now carries user 2's token. The person looking at tab A believes they act as user 1 in tenant 1 and in fact act as user 2, possibly in a different tenant. This will matter more when approval screens arrive. Also an anonymous tab (login page) silently receives a token it never asked for.
2. Token injection and exposure. Any script or extension content script in the same origin that opens the channel can read every refreshed access token (the channel is a broadcast) and can set the token or end sessions in every tab. This is no worse than XSS in the page itself (such code can read module memory anyway through other means), so I rate this part Low, but the channel adds a second place where the token exists and removes the benefit of keeping it in one module.

Required fix (either is acceptable, option A preferred):
- A. Do not send the token. Send only a `refreshed` signal (no secret). A tab that needs a token takes the Web Lock and either finds that the signal arrived since its last refresh and refreshes itself once through the cookie (sequential refreshes under the lock are safe: each rotates the current cookie), or it does so on its next 401 as today. This removes the token from the channel entirely and the identity problem with it, because each tab always gets the token of whoever owns the cookie now, and then calls `GET /api/auth/me/` and compares the user id with its state; on a mismatch it must show the session-ended state (reload the app state) rather than keep acting.
- B. If the token must be shared, include the user id with it, adopt it only when it equals the tab's current user id (or the tab has no user), and for a different user end the session in that tab with a clear message. Still re-validate through `/me/` after adoption.
Add tests: a token for another user is not adopted; forged `token` and `session_ended` messages from a non-app sender are ignored where possible; a second login in another tab does not leave the first tab acting as the new user.
Also bound `expiresAt` received from a message (reject values more than the access lifetime in the future) if the token stays in the message.

Owner: frontend-dev.

### F2. `safeInternalPath` does not block tab, carriage return and newline characters. Severity: Low (latent), fix in the same pass. A test is required.

File: `frontend/src/pages/validation.ts:11-15`; use at `LoginPage.tsx:53,57,80`.

The function rejects non-strings, anything not starting with `/`, `//` prefixes and any backslash. I ran it against a list: `//evil.com`, `/\evil.com`, `javascript:...`, `https://...`, `///evil.com` are blocked; but `"/\t/evil.com"`, `"/\n/evil.com"` and `"/\r/evil.com"` are accepted, and a browser URL parser deletes those characters, turning each into `//evil.com`, which resolves to `https://evil.com` (checked with `new URL(candidate, origin)`). Today the value comes only from the router location the app itself recorded (`routes.tsx:34`) and a real pathname cannot contain a raw tab or newline (the browser percent-encodes them), so I could not make it exploitable from outside; but the validator exists to block exactly this class and has no direct test (the PR says so). React Router can fall back to a full page navigation when `pushState` refuses a cross-origin URL, so a bypass would be an open redirect, not just an error.

Required fix: reject any character below U+0020 or U+007F and any space, and finish with a structural check: `new URL(candidate, window.location.origin).origin === window.location.origin` and the resulting pathname equals the candidate's path. Add a direct test with at least the 18 inputs I used: `//evil.com`, `/\evil.com`, `/<TAB>/evil.com`, `/<LF>/evil.com`, `/<CR>/evil.com`, `/%2f/evil.com`, `/%5cevil.com`, `javascript:alert(1)`, `https://evil.com`, `///evil.com`, `/..//evil.com`, a lookalike slash (U+2215), a zero-width character, NUL, and a plain `/items?x=1` that must pass.

### F3. A refresh with no timeout holds the cross-tab lock indefinitely. Severity: Low.

File: `frontend/src/api/client.ts:154-186` (`withRefreshLock`, `performRefresh`).

The Web Lock is released when the tab closes (good), but a refresh `fetch` that never completes (a stalled connection, a suspended laptop) holds the lock and the in-flight promise for as long as the browser keeps the request, so every other request in every tab waits behind it. No `AbortSignal.timeout` is used. Fix: abort the refresh after a bounded time (for example 15 seconds), treat that as a network error (session kept, offline notice), and release the lock.

### F4. Access token can reappear in memory after logout in the same tab, and an anonymous boot broadcasts "session lost" to other tabs. Severity: Low.

Files: `client.ts:184-185` (a refresh that resolves after `endSessionLocally` still calls `setAccessToken` and `announceToken`), `client.ts:81-87` and `AuthContext.tsx:239-252`.

1. A refresh started by one request and still in flight when the user clicks Log out can finish after the logout cleared memory, store a token and announce it to other tabs. On the server that token is dead because logout revokes the family (the S2-01 F8 lock closes the race), so this is a stale in-memory value, not a live session; but the UI and other tabs may briefly hold a token that only yields 401s. Fix: a generation counter incremented by `endSessionLocally`; `performRefresh` discards its result if the generation changed.
2. Every first load of an anonymous visitor runs the boot refresh, gets `401 refresh_token_missing`, and `reportSessionLost` broadcasts `session_ended` with `reason: "lost"`. Other tabs call `onClear()` first (memory cleared) and then the reducer, which ignores it unless they were signed in. If another tab of the same browser is signed in, a stale cookie state cannot occur (they share the cookie), so I found no way this signs out a healthy tab; but broadcasting from a failed boot is noise and invites future bugs. Fix: do not broadcast when the failing refresh was the boot refresh of a tab that never held a session.

### F5. The Vite dev server listens on 0.0.0.0 and proxies `/api`; the Dockerfile runs it as the only web image. Severity: Low for development, High if used in production (infra item).

Files: `frontend/vite.config.ts:344-346`, `frontend/Dockerfile` (`CMD ["npm", "run", "dev"]`), `docker-compose.yml` `web` service (`5173:5173`).

For local work this is acceptable (`changeOrigin: false`, no `secure: false`, no wildcard proxy, `/api` only). Notes for infra: the compose service publishes the dev server and its API proxy on all host interfaces; bind the published port to `127.0.0.1` in compose. The dev server must never be the production web service: it serves source, has its own file-serving surface and no cache or security headers. A production image should serve the built `dist/` from a static server with the headers below. There is no such image yet; it is not part of this task but is required before the first deploy.

### F6. Smaller observations. Severity: Info or Low.

1. `parseRetryAfter` (`errors.ts`) accepts any finite non-negative number, including very large ones; a huge value would show a very long countdown. The backend only sends bounded values (at most the lockout of 15 minutes), so cap the displayed countdown (for example at 24 hours) as hygiene. NaN, negative and HTTP-date values return `null` correctly.
2. The local lint rule `no-literal-jsx` works for JSX text and for the listed attributes, and `lint.test.ts` proves it, but it can be evaded: a string in an expression container used as a child (`{"Hello"}`), a string in a conditional (`aria-label={ok ? "Yes" : "No"}`), strings in `.ts` helpers, and attributes not in the list. Rule 7 is a design-quality control, not a security control; keep the copy-parity tests as the second line, and treat the rule as a best-effort guard.
3. Role gating (`/import` Forbidden for approver and viewer, navigation by role) is cosmetic. Confirmed: no security decision depends on the client; the user and role come from `GET /api/auth/me/` (never from the token), and the backend permission classes are the control. State this in the S2-08 and later task descriptions so nobody relies on hidden buttons.
4. The boot refresh runs on every first load and rotates the refresh token each time a tab opens (the lock serialises it). Harmless, but it shortens the practical margin for the family cap; acceptable.
5. The 4 MB font and the one inline `style` attribute usage (`Logo.tsx`, `States.tsx`) are set through React props. React applies them through the CSS object model, not as HTML attributes, so a strict CSP without `'unsafe-inline'` for styles still works (to be confirmed in a browser).
6. `<html lang="es">` is static in `index.html`; the app should update it with the language (accessibility; not security).
7. Request ids: `X-Request-ID` is read if present and shown with the code; the backend does not send one yet. Nothing sensitive is shown.

## Tests: what they prove and what they do not

- The 276 tests use a mocked `fetch` against the contract the builder read from `backend/accounts`. They prove the client logic (single flight with fake timers, one retry, each failure code, 429 `Retry-After`, offline, logout after expiry, nothing token-like in storage or console, contrast, copy parity). They do not prove behaviour against the real backend, real cookies (`HttpOnly`, `SameSite=Strict`, path scoping), real Web Locks across two tabs (stubs), real BroadcastChannel across origins and extensions, CSP, or any browser-specific navigation behaviour. The Playwright task must cover: two real tabs refreshing at once with a rotating cookie; sign-in as a second user in another tab (the F1 case); logout in one tab ending the others; the real cookie never visible to script; the reset link flow; a forged `from` redirect.
- No test was weakened; the removed test is the placeholder `smoke.test.ts`.
- `crossTab.test.ts` ("a newer token from another tab replaces ours") pins the F1 behaviour as a feature. It must be replaced by tests for the corrected design.

## Items for infra and the human (not code in this PR)

1. Hosting: the SPA and the API must be under one registrable domain (same origin through a reverse proxy is the simplest), because the refresh cookie is `SameSite=Strict` and scoped to `/api/auth/token/`. Two `*.up.railway.app` hosts are cross-site and the refresh would fail silently. The human decides the domain; infra documents the proxy.
2. Production web image: serve `dist/` from a static server (not Vite dev). Headers to set at that server: `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` (the built `index.html` has no inline script; confirm style behaviour in a browser, and add a nonce or hash only if a violation appears), `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` (or `strict-origin`), `Permissions-Policy` empty, and `Cache-Control: no-store` for `index.html` with long immutable caching for hashed assets. The API already sends `no-store` on token responses.
3. `AUTH_ALLOWED_ORIGINS` must contain exactly the SPA origin (scheme, host, port, no trailing slash); in dev the backend defaults to `http://localhost:5173`, which matches the Vite port. If the SPA is same-origin with the API, browsers still send `Origin` on POST, so the entry is required.
4. Compose: publish the dev server on `127.0.0.1` only; set `VITE_DEV_API_PROXY_TARGET=http://api:8000` when the dev server runs in a container (the PR notes this).
5. Font: 4 MB is cacheable and self-hosted; a subset build is a performance follow-up, not a security issue.
6. Human: confirm the MPL-2.0 dev-only tooling packages are acceptable under the licence rule (they are not shipped); confirm whether a missing `Origin` should be refused on login (see S2-01 re-review; unchanged).

## Later tasks

- Playwright with a live backend: the scenarios listed above (S2-xx test task); axe per screen, theme and language.
- S2-02 follow-up screens: MFA enrolment, recovery code and step-up UI once designed; until then `mfa_enrollment_required` and `step_up_required` show raw server text and code (acceptable, but the approval flow in a later sprint must not ship without a step-up screen).
- OpenAPI-generated types (replace the hand-written `types.ts`) so the contract cannot drift silently.
- A language-preference endpoint (backend) so the language is not kept only in `localStorage`.

## Required before merge

| ID | Item | Owner |
|---|---|---|
| F1 | Remove the token from the cross-tab message (or bind it to the user id and re-validate through `/me/`); replace the test that pins the old behaviour | frontend-dev |
| F2 | Harden `safeInternalPath` (control characters, structural origin check) and add a direct test | frontend-dev |

F3, F4 and the observations may be fixed in the same pass or tracked as one follow-up task. F5 and the infra list are required before the first deploy.

## Status

BLOCKED until F1 and F2 are fixed. After that, security re-reviews only `frontend/src/api/crossTab.ts`, `client.ts`, `auth.ts`, `pages/validation.ts` and their tests; no other change is expected to be needed for approval.

---

# Re-review of b2b548f (fixes for F1, F2, F3, F4, F6)

- Reviewed: `a37d43f..b2b548f` (files: `api/crossTab.ts`, `client.ts`, `auth.ts`, `errors.ts`, `auth/AuthContext.tsx`, `auth/appReload.ts`, `pages/validation.ts`, `eslint-rules/no-literal-jsx.js` and their tests), 2026-12-23.
- Method: scratch worktree, `npm ci`, lint, typecheck, the 334 tests (all pass), `npm run build` (no source maps), `npm audit --omit=dev` (0), plus my own throwaway tests (deleted): forged BroadcastChannel messages, a 200,000-input fuzz of `safeInternalPath`, and an ESLint evasion file. No browser, so real two-tab behaviour is still judged by reading (the Playwright task covers it). `package.json`, `package-lock.json`, `vite.config.ts` and the Dockerfile are unchanged in this commit, so the dependency and licence results of the first review stand.

## Verdict: APPROVED

F1 and F2 are fixed and the fixes hold under attack. I found no new blocking issue. The remaining items are Low and may be fixed in a follow-up.

## F1: channel carries signals only

- `crossTab.ts` messages are `refreshed`, `signed_in` or `session_ended` with an exact key set (extra keys, a token, a user id or a code make the message invalid, `isSignal` lines 24-34).
- Forged messages: my test posted the old token message, a `refreshed` message with a `token` key, a `signed_in` message with a `userId`, a `session_ended` with a `code`, and one valid `refreshed`. The access token stayed unchanged; only the one valid signal reached the handler (the extra-key and old-shape messages were dropped).
- No tab adopts anything from a message. A signal makes a tab check for itself through the cookie under the Web Lock and then `GET /api/auth/me/`.
- A forged `session_ended: logout` cannot sign anyone out: the tab refreshes through the cookie, the refresh succeeds, the tab stays signed in (`AuthContext.tsx` `handleSignals`). A forged `signed_in` or `session_ended` can only cause one extra refresh per tab.

Questions asked:

1. User-switch reload loop: not possible without repeated sign-ins. Tab A (user 1) gets `signed_in` from tab B (user 2), refreshes through the cookie (user 2's), `/me` returns user 2, ids differ, A clears its token and reloads (`verifyIdentity`, `appReload.run()`), boots as user 2. Both tabs then follow the one cookie. The cookie only changes on a sign-in, so tabs cannot flip-flop on their own; they would have to be signed in alternately by a person.
2. Refresh storm by signal abuse: signals are debounced 300 ms into one batch, a `refreshed`-only batch causes one `/me` call and no refresh (a valid token is used), and quiet checks do not re-broadcast `session_ended`. A `session_ended` or `signed_in` batch causes one refresh per tab, serialised by the Web Lock; each refresh announces `refreshed`, which in turn causes one `/me` check in the other tabs, and it stops there (no refresh in response to `refreshed`). The cost is bounded by about N refreshes and N squared `/me` calls per batch, with N the number of open tabs. A same-origin script can repeat this every 300 ms, but that attacker already has XSS-level access; the backend's per-IP refresh limit (60 per 15 minutes) then answers 429, which the tab treats as "keep the session". Accepted (Info).
3. Stale identity after a quiet check (Low, F7 below): a quiet `/me` check that finds the session dead clears the token silently and the catch swallows the error, so the tab keeps showing the old user until the next request fails and opens the dialog. No data is exposed beyond what was already on screen.
4. Reload preserves no sensitive state: `window.location.reload()` drops all in-memory state, the token (cleared first) and form contents; nothing sensitive is in storage, and the reset fragment was already removed. The URL (path and query) survives and is re-authorised by the server for the new user. Brief exposure: until the debounce, refresh and `/me` finish, the old user's data stays on screen in the background tab (a few hundred milliseconds after the other tab signs in).

### F7 (new, Low). Identity is verified after the refresh completes, not inside it.

Files: `client.ts` `performRefresh` (calls `hooks.onRefreshed()` after storing the token), `AuthContext.tsx` `verifyIdentity`.

When tab A refreshes and the cookie now belongs to another user, A holds the new user's token for the time of one `/me` round trip while its UI still shows the old user; a request sent in that window carries the new user's token. The window is tiny and the app has no write screens yet, but approval screens (later sprints) make "act as someone else under another name" matter. The refresh response already contains the user (`token_response(pair, user)`), so the client can compare `user.id` with the identity shown before it stores the token and before it resolves the refresh promise; on a mismatch it should discard the token and reload. Fix before the first screen that writes data (S2-08 or later); not a blocker now. Also let the quiet path (`verifyIdentity(true)`) dispatch the session-lost state, or at least mark the tab, when it finds the session dead.

Environments without `BroadcastChannel` still get the check after each tab's own refresh (`onRefreshed`), so a missing channel degrades to a delay of at most one access-token lifetime, not to a wrong identity.

## F2: `safeInternalPath`

Rewritten (`validation.ts:83-105`): refuses non-strings and empty, anything not starting with `/`, `//`, every control character, space, backslash, no-break and zero-width and separator characters, percent-encoded slash, backslash, control characters, `%25`, and anything for which `new URL(path, origin)` changes origin or path. Results: my 200,000-input random fuzz (alphabet of slashes, backslashes, tabs, CR, LF, spaces, percent encodings, lookalike slashes, NUL, `@`, `:`, `#`) produced no accepted value that resolves cross-origin, starts with `//`, contains tab, newline or backslash, or becomes cross-origin after the browser deletes tabs and newlines. `/\t/evil.com`, `/\n/evil.com`, `//evil.com`, `/%2f/evil.com`, `/%252f`, `/a/../b` and `/./x` are refused; `/items`, `/items?x=1`, `/suppliers/12`, `/items?q=a%20b` are accepted. The direct test file (24 rejected, 5 accepted) exists.

## F3, F4, F6

- F3: `fetchNetwork` aborts the refresh after 15 s (`REFRESH_TIMEOUT_MS`), treats it as a network error (session kept) and clears the timer; the lock is released when the promise settles.
- F4: a generation counter is bumped by `endSessionLocally` and `reportSessionLost`; `performRefresh` throws instead of storing a token that arrives after a logout or loss. The boot refresh is quiet, so an anonymous load no longer broadcasts "session lost".
- F6: `Retry-After` is clamped 0 to 3600 and NaN, negative, infinite, empty and date values give `null`. `no-literal-jsx` now catches strings in expression containers, template literals, ternaries and logical branches (my evasion file: six violations reported: `{"Hello"}`, `` {`Hi`} ``, `{ok ? "Yes" : "No"}`, `{ok && "Maybe"}`, `aria-label={ternary}`, `` title={`..`} ``). A string inside an array `.join()` still evades it (Info; rule 7 stays a best-effort guard backed by the copy-parity tests).
- F5 (dev server on 0.0.0.0, dev Dockerfile as the only web image): unchanged by decision; remains an infra item below.

## Tests

334 pass. The new `crossTab.test.ts` and `auth/crossTabApp.test.tsx` cover forged messages, user switch, logout and loss propagation, a 60-signal storm giving one refresh, and the silent anonymous boot. The old test that pinned token adoption is gone, replaced by the opposite expectation. Not proven (as before): real Web Locks and BroadcastChannel across real tabs, real cookies, CSP.

## Required before first deploy (infra and human)

1. Production web image serving `dist/` statically (the Dockerfile still runs Vite dev), with the CSP and headers listed in the first review; compose should publish the dev port on `127.0.0.1` only.
2. SPA and API under one registrable domain (human decision on the domain); `AUTH_ALLOWED_ORIGINS` set to exactly the SPA origin.
3. Human: confirm the dev-only MPL-2.0 tooling packages are acceptable.
4. F7 before the first screen that writes data.

## Later tasks

Playwright with a live backend: two real tabs refreshing at once; sign-in as a second user in another tab (must reload into the new identity); logout in one tab ending the others; forged `from` redirect; the real cookie never visible to script. Axe per screen. MFA enrolment, recovery and step-up screens before any approval flow. OpenAPI-generated types. A language-preference endpoint.

## Status

APPROVED. The human merges after the standard diff read (this PR is Standard review in the backlog, but it handles tokens; the first review's F1 and F2 are closed).
