# Frontend

React, TypeScript and Vite. Spanish and English through react-i18next. The app shell, i18n and authentication screens are S2-07; the data screens are S2-08; the import wizard is S2-09; signing in from a one-time link, Account security and replacing the authenticator are S2-33.

## Run it

```
docker compose up        # from the repo root: API, worker, Postgres, Redis
npm --prefix frontend install
npm --prefix frontend run dev    # http://localhost:5173
```

`npm run dev` serves the app and proxies `/api` to the Django API (`VITE_DEV_API_PROXY_TARGET`, default `http://localhost:8000`). The browser only talks to the Vite server, so the refresh cookie (HttpOnly, SameSite=Strict, path `/api/auth/token/`) is same-origin. Copy `.env.example` to `.env.local` to override. The file lists names only; never put secrets in a `VITE_` variable, they are public.

In the API's local settings `AUTH_ALLOWED_ORIGINS` already allows `http://localhost:5173`. Production needs the SPA and the API under one registrable domain (S2-01 review).

Commands: `npm run lint`, `npm run typecheck`, `npm test`, `npm run build`.

## Rules the code follows

- **Tokens.** The access token lives in memory (`src/api/tokenStore.ts`). It is never in localStorage, sessionStorage, a cookie, the URL or the console. The refresh token is an HttpOnly cookie the code cannot read; it is sent only to `POST /api/auth/token/refresh/` (with `credentials: "include"` and `X-Auth-Refresh: 1`) and, by its cookie path, to logout.
- **Refresh.** Single-flight in a tab (one shared promise) and across tabs (Web Locks, `navigator.locks`; a `BroadcastChannel` carries signals only, never a token). Where Web Locks is missing the fallback is single-flight inside one tab only; two tabs could then refresh at the same moment and the server would end the session as a reuse. Every supported current browser has both APIs. A request is retried once after a successful refresh. Logout refreshes first when the access token has expired.
- **Identity.** A refresh answers with the user the new token acts for. If that is not the user on screen (another tab signed in as someone else), the token is dropped, no waiting request is retried and the app reloads (S2-07 review F7).
- **One-time links (S2-33).** `src/mfa/linkToken.ts` must stay the first import of `main.tsx`: it takes the token of `/mfa-setup#token=...` into memory and removes it from the address bar before any other script runs. The token, setup key, recovery codes and passwords are never stored, logged or put in a URL.
- **Step-up.** `src/components/StepUpDialog.tsx` asks for a fresh code: open it before a sensitive action, or when the API answers `step_up_required`, and repeat the action in `onVerified`.
- **API types.** `src/api/schema.d.ts` is generated from `backend/openapi.yaml`: run `npm run generate:api` after a backend change and commit the result. `src/api/schema.test.ts` fails when it is stale. `src/api/types.ts` only names those types; never write a shape by hand.
- **Data screens.** `src/data/ListScreen.tsx` (search, filters, order and page in the URL) and `src/data/RecordScreen.tsx` with `recordForm.ts` (validation, server messages word for word, unsaved changes) are shared; a new entity adds its columns, fields and rules. An edit sends only the changed fields.
- **Import wizard.** `src/imports/`. Until the file is uploaded the state is in the page; from then on `/import?job=12` and the job's status decide the step (`jobState.ts`), so a reload or a link shows the same. `useImportJob` asks for the job while a worker is on it. Uploads use XMLHttpRequest (`src/api/xhrFetch.ts`), because fetch cannot report progress; they go through the same token refresh as every other call.
- **No hardcoded strings.** The local ESLint rule `local/no-literal-jsx` (`eslint-rules/`) fails on JSX text and on `aria-label`, `title`, `placeholder`, `alt` literals. `src/lint.test.ts` proves it fails.
- **Copy.** `src/locales/en.json` and `es.json` are copies of `docs/design/copy/*.json` (owned by the design agent). `src/i18n/copy.test.ts` fails if they differ from the design files, if the two languages differ in keys or placeholders, or if a key used in code is missing. To change copy, ask design to change `docs/design/copy`, then copy the files here. Never edit them here. Keys are flat (`keySeparator: false`) and messages are ICU (`i18next-icu`).
- **Theme.** `src/theme/tokens.css` is `docs/design/tokens.json` as CSS custom properties (light, dark by `prefers-color-scheme`, `[data-theme]` override, compact density, reduced motion). `src/theme/tokens.test.ts` fails if it drifts and recomputes every WCAG pair in `docs/design/accessibility.md`. Every button, input, select and icon button uses the one `--control-height`.
- **Icons.** Material Symbols Outlined, self-hosted from the `material-symbols` package. No Google Fonts request at runtime.
- **Language.** First visit: browser language, else Spanish. The choice is saved on the device and per user id. The API has no endpoint to save the user's language yet, so it is not saved server-side (needs backend work, api-needs N1).
- **Errors.** `src/i18n/errorText.ts` maps backend codes to the design copy. A code with no copy shows the server's message verbatim plus the code. The code is always shown.
