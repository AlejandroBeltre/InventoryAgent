# Handoff checklist for frontend-dev

**Use only after the owner has approved.** Check `docs/design/APPROVALS.md`: build only screens, components and theme whose row is Approved. That file belongs to the owner and orchestrator; design does not edit it. If a row is missing or not Approved, stop. The mockups are the visual and behavioural reference, `flows.md` and `components.md` are the spec, `copy/*.json` is the text, `tokens.json` is the theme, `api-needs.md` lists what to request from backend-dev (do not change API contracts yourself).

## Before building a screen

1. Row Approved in APPROVALS.md, and any owner decisions from `open-questions.md` recorded there. If a decision changes copy or tokens, ask design to update first.
2. API for the screen exists, or the fields are in `api-needs.md` and backend-dev has agreed. Use the typed client from the OpenAPI schema (S2-07).
3. Theme: implement `frontend/src/theme/` from `tokens.json` (CSS variables for light and dark, density, focus ring, reduced motion) only once the theme is approved. `mockups/tokens.css` is the reference.

## Implementation notes

- MFA (S2-02): follow `flows.md` section "S2-02 Two-step verification". Keep the challenge token in memory only; clear recovery codes and the secret from state when leaving their screens; draw the QR client-side (flag the library and licence); read the step-up window from the API; auto-submit on the sixth digit AND keep the visible Verify button; test wrong code, locked, rate limited, expired challenge, clock hint, recovery code path, forced enrolment with the "I saved them" gate, disable blocked by policy, step-up dialog with stale proof (403 `step_up_required`), and keyboard-only use of the digit boxes. The one-time link, replace and Team verification screens (Q20, Q22) are in `flows.md`: read the link token from the URL fragment into memory and clear the fragment at once; never store or log the token or `enrolment_url`; test each `link_*` and `replace_*` state, that cancelling a replacement changes nothing, that the link is shown once, and that non-administrators get 403. Team verification also needs the member list (api-needs N25).
- Units (S2-21, Q17): load `GET /api/units/` for the selects; render labels from copy keys `unit.<code>`, `pack.label`, `net.label`; never show a bare pack number; item has no pack size. Test both-or-neither net content (each field missing, each present), weight or volume only, packaging-only pack unit, "1 bag" vs "2 bags" and the same in Spanish, and that every quantity cell has a unit. All quantities are decimal (Q19): follow the Quantities section in `flows.md`, after the API change (S2-29). Keep values as strings; test 0.001, the maximum, 2.1255, "12,5", 1e3, 0, a negative, and the read-back of 1.500.
- Icons: self-host Material Symbols Outlined (Apache-2.0) and flag it as a new dependency and licence in the PR (rule 6); do not load Google Fonts at runtime. Use the icon table in `components.md` and keep the text alternatives.
- No delete UI anywhere for history data (decision Q14). Do not build delete buttons, dialogs or endpoints calls; supplier parts use deactivate (`is_active`, built in S2-21).
- One `--control-height` token for every control; test that a toolbar row's controls have equal computed heights.
- Logo: build from the approved concept in `brand.html` as an inline SVG component; favicon from the symbol.
- i18n: react-i18next with `keySeparator: false`, `nsSeparator: false`; ICU plurals need `i18next-icu` (flag the dependency and its licence in the PR, rule 6). Copy files are copied from `docs/design/copy/` into the frontend translation location; do not retype strings. No string literals in components (lint rule).
- Formats: `Intl` helpers for number, money (tenant currency), date; locale `en-US` and `es-419` unless the owner decided otherwise. Imports and API use ISO dates.
- Errors: map API `code` to `err.*`, `val.*`, `import.row.*`, `import.err.*`; show `common.error_code`; unknown codes show the server message and the code. Never swallow an error or render an empty list on failure.
- Roles from the current-user endpoint; hide actions the role can never do; `aria-disabled` for temporary states. The server enforces; the UI never decides permission.
- Session: silent refresh, then the non-dismissible session-expired dialog on `token_expired`; keep form state.
- Mockup-only code (`mock.*`, the review bar, simulated timers, the sample import data, `index.html` strings) must not be ported.

## Tests to write per screen (S2-07, S2-08, S2-09)

| Area | What must be tested |
|---|---|
| Copy | Test fails on a missing key in either language and on an unused `t()` key; same key set in `en.json` and `es.json`; plural forms render for 0, 1 and many in both languages |
| Languages | Each screen rendered and asserted in EN and ES; language switch changes all text, `<html lang>`, and persists per user |
| Roles | Each screen as admin, buyer, approver, viewer: visible actions, read-only form, hidden Import nav, 403 on Import for viewer and approver |
| States | Loading, empty, filtered-empty, error with code, forbidden, offline (banner, write controls `aria-disabled`, network error on submit), session expired (dialog, form kept), no active organisation (4 reasons) |
| Validation | Every rule in `flows.md` per form: values at the boundary and just beyond (quantity 0 and 0.001, pack size 0 and 0.001, a fourth decimal, lead time -1 and 0, cost -0.01 and 0, on hand -1 and 0, delta 0, received one day before ordered, end before start, duplicate SKU, duplicate count date); summary, field errors, focus |
| Import | Mixed, clean, all-invalid, too large, wrong type, missing columns, unreadable, commit failed; error report columns and the downloaded CSV; nothing is silently corrected; no auto-commit |
| Loud failure | INSUFFICIENT_DATA, stale, demotion badges and banners render with text and icon; failed import banner on Items and Import |
| Accessibility | axe (or equivalent) in Playwright on each screen in both themes and both languages with zero serious violations; keyboard-only run of each flow; focus visible; focus order; dialogs trap and restore focus; live regions announce; reduced motion; 200 percent zoom; 320px width reflow |
| Contrast | A unit test computes every pair listed in `accessibility.md` from `tokens.json` and fails below 4.5 (text) or 3 (UI); this replaces the hand-calculated table as the source of truth |
| Security-relevant UI | No tenant id from the client trusted for scoping; logout clears tokens; password fields allow paste and use `autocomplete` values; no secrets in client storage beyond the tokens policy agreed with security |

## Visual sign-off

Compare each built screen against the mockup in both themes and both languages; deviations need design or owner agreement.

## What the designer could not verify (check first)

I had no browser or shell. Not checked: mockup scripts running without errors in a real browser; the exact output of `Intl` for `es-419`; hand-calculated contrast values (recompute with a tool); dialog focus behaviour across browsers; narrow-window layout; screen-reader announcements; Spanish text length in tight components.
