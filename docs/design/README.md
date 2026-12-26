# Sprint 2 design package

Status: **proposal, not approved.** Nothing here is built. The owner approves each screen in `docs/design/APPROVALS.md` (the owner register, maintained by the orchestrator and the owner, not by design). Per CLAUDE.md no frontend work, including `frontend/src/theme/`, starts on a screen until its row there is Approved, and an approval is only the human's own message or their approval on the design PR.

**Revision 2 (2026-12-21)** applies the owner's feedback: new logo concepts and palette (ink-slate, cobalt, brass accent), Material Symbols icons, one control height, wider search, no deletes in the UI (decided Q14), mockup navigation and persistent review controls, centered sign-in. The acronym used earlier is gone everywhere; the working name stays "Motor de Decisiones de Inventario" / "Inventory Decision Engine" until you choose a brand name (Q12b, open). Units of measure and pack size are untouched and pending your decision (Q17).

**External resource note:** the mockups load the icon font Material Symbols (Outlined) from Google Fonts. This is the one owner-approved exception to "no external resources", so open them with internet access; if the font cannot load they fall back to text labels. The real app must **self-host** the font (Apache-2.0; frontend-dev adds it later as a flagged dependency per rule 6). Icons always have text alternatives.

Scope: S2-01 (auth screens), S2-02 (MFA placeholder only), S2-07 (app shell, i18n), S2-08 (data screens), S2-09 (import wizard), plus reusable tier and INSUFFICIENT_DATA status components (FR-G2 style) for later.

## How to review (about 30 minutes)

1. Open `mockups/index.html` by double-clicking. No server needed. Internet is only needed for the icon font; without it icons fall back to text.
2. On every page use the dark strip with the brass underline at the top: language (EN/ES), light/dark, role, state, density, plus links to the mockup index and the brand page. Everything on the page changes for real, and your choices persist as you click from page to page. Every button and link that has a destination navigates (sign in goes to Items; the nav, account menu and Back buttons work).
3. Walk the checklist below. Write decisions in the PR or against `open-questions.md`.
4. The mockups are static: forms validate in the browser but nothing is saved.

## Files

| File | What |
|---|---|
| `README.md` | This index, principles, roles, navigation, checklist |
| `flows.md` | Per screen: purpose, roles, data, actions, every state, keyboard, screen-reader labels |
| `components.md` | Component specs with states and accessibility |
| `tokens.json`, `mockups/tokens.css` | Colour (light and dark), type, spacing, radius, elevation, motion, focus |
| `accessibility.md` | Contrast table with numbers, keyboard and screen-reader rules |
| `copy/en.json`, `copy/es.json`, `copy/README.md` | Every user-facing string, same keys in both languages |
| `mockups/` | Clickable static HTML (see index.html) |
| `open-questions.md` | Decisions the SOW does not make, with options and a recommendation |
| `api-needs.md` | Fields and endpoints the screens need that may not exist (proposed) |
| `handoff-checklist.md` | For frontend-dev, used only after approval |

## Design principles

1. **Calm.** Cool grey-slate neutrals, one cobalt accent, a brass touch only in the logo and nav marker, no gradients, no glass, no decorative shadows. Cards are bordered, not floating.
2. **Dense where data is dense.** Tables are the product. Tabular numerals, comfortable default with compact option.
3. **Loud failure (NFR-1, rule 3).** INSUFFICIENT_DATA, failed jobs, stale data, tier demotions and load errors are never hidden, never shown as an empty list, and always carry text, icon and (for errors) a machine-readable code.
4. **Nothing is silently corrected.** The import review step says so on screen. Forms show server errors per field and in a summary.
5. **Accessible first.** WCAG 2.2 AA in both themes, full keyboard use, visible focus, no colour-only meaning.
6. **Two languages are equal.** Every string is keyed; the mockups render from the same keys in both languages; layouts tolerate Spanish being ~25% longer.
7. **Honest data.** Screens show only data the backend has or marks it "proposed" (see api-needs.md).

**Round 4 (2026-12-26)** adds decimal quantities on every quantity field (Q19) and the S2-26 screens: one-time enrolment link, replace authenticator, and Team verification for administrators (Q20, Q22). These were opened and exercised in Chromium in both languages.

## Roles matrix per screen

Source: `backend/accounts/roles.py`. Data screens need VIEW to read and EDIT_DATA to change (admin, buyer). Approver and viewer are read-only on data in Sprint 2 (approver acts on proposals in a later sprint). N/A means not reachable.

| Screen | admin | buyer | approver | viewer |
|---|---|---|---|---|
| Login, reset, change password | yes | yes | yes | yes |
| No-active-organisation | any user without active membership | | | |
| Items, suppliers, supplier parts (list, detail) | read, create, edit, deactivate | read, create, edit, deactivate | read | read |
| Sales, purchases | read, create, edit (no delete, Q14) | read, create, edit (no delete) | read | read |
| Stock: overview, counts, adjustments, stockouts | read, create, edit (no delete) | read, create, edit (no delete) | read | read |
| Import wizard and recent imports | yes | yes | forbidden (403 page) | forbidden (403 page) |
| Team verification | yes | forbidden (403 page, not in the navigation) | forbidden | forbidden |
| MFA step | required (Q26) | optional, required if the tenant setting is on | required | optional, required if the tenant setting is on |

After an administrator reset, two-step verification is required for that member, whatever the role, until they set it up again.

The elevated-approver flag changes nothing on these screens.

## Navigation map

```
Login ── Forgot password ── Reset confirm (link in email)
   └─ (S2-02) Verification code
   └─ No active organisation (logout, change password still available)
App shell  [top bar: logo and name, organisation name, EN|ES, user menu]
 └ sidebar "Data": Items | Suppliers | Sales | Purchases | Stock | Import*
     Items ── Item form ── Supplier part dialog
     Suppliers ── Supplier form (lists items sold)
     Stock tabs: Overview | Counts | Adjustments | Stockouts
     Import*: wizard 1 Choose data, 2 Upload, 3 Review, 4 Result + Recent imports
 └ account menu: signed-in-as, change password, log out (language switch is in the top bar; appearance toggle only if Q11 option A is chosen)
 * hidden for approver and viewer
Global: loading, offline banner, session-expired dialog, 403, 404, 5xx with code, load-failed
```

Later sections (review queue, settings, users, audit log) are omitted for now (open question Q2).

## Review checklist for the owner

Tick each; note what to change.

**A. Look and feel (any page)**
- [ ] Logo (`mockups/brand.html`, three concepts, concept A recommended): pick one; it then appears in every header, the login card and the favicon. Decide Q12, Q12b (brand name, open).
- [ ] Palette (cobalt on cool slate, brass accent), type, density. Light and dark. Decide Q11.
- [ ] Icons: edit, deactivate, reactivate, eye, filter, search. Are they clear? Do the icon-only row buttons look right in both languages?
- [ ] Heights: in every toolbar the search, selects, date fields and "Clear filters" are the same height; search is wide and the placeholder is not cut.
- [ ] App name stays the working name; the logo wordmark uses it and is one key to replace.
- [ ] Switch language: is every string Spanish, natural, and consistently "usted" (Q1)?

**B. Login, reset, no organisation (`mockups/login.html`)**
- [ ] Look at: wrong password message (generic), lockout and rate-limit messages with codes, reset request (same answer for any email), reset confirm errors, the "no active organisation" page (logout and change password present), session-expired dialog, MFA placeholder.
- [ ] Decide: Q7 session expiry, Q16 lockout wording, Q1.

**C. App shell (`mockups/shell.html`)**
- [ ] Look at: sidebar by role, tenant name, user menu, language switch placement, offline banner, 403, 404, 500 with code, load failed, narrow window.
- [ ] Decide: Q2 later sections, Q6 language switch, Q8 currency, Q9 formats.

**D. Items (`mockups/items.html`) and Purchases (`mockups/purchases.html`)**
- [ ] Look at: search, sort, filters, pagination, empty state, form errors (try empty SKU, pack size 0, received before ordered), deactivate confirmation, supplier part dialog, read-only view as viewer, tier badge column.
- [ ] Decide: Q4 hidden vs disabled, Q5 who edits, Q14 (decided: no deletes, "contact support" note), default-location note. Open the Status column: text-only pills (Active, Inactive, Pending, Received). Units and pack size are intentionally unchanged (Q17 pending).

**B2. Two-step verification (`mockups/login-mfa.html`, `mockups/security.html`)**
- [ ] Verify screen: type 123456 (auto-advance, auto-submit); anything else shows the error with the clock hint; try Backspace, arrows and paste. Use a recovery code; locked; rate limited; expired step; the two session edge screens.
- [ ] Forced setup: explanation, QR placeholder with setup key and Copy key, confirm code, ten recovery codes shown once with the "I saved them" box. New: the one-time link views (`link_signin`, `link_required`, `link_invalid`).
- [ ] Account security: status, regenerate codes (step-up), turn off (blocked when required: switch role to Approver or Administrator, or open "enabled_required"), replace authenticator (step-up, then the `replace_*` views; the current app works until the new one is confirmed), step-up preview dialog (three wrong tries lock).
- [ ] Team verification (`mockups/team.html`, administrators only): status per member, create a one-time link, reset, and the link shown once. Is the wording clear about checking who is asking? Switch the role to see it disappear.
- [ ] Decide Q23 to Q25 (Q20 to Q22 were decided on 2026-12-23, Q26 on 2026-12-26).

**D2. Units (decided Q17; items.html, parts.html, purchases.html, stock.html)**
- [ ] Items list: stock unit and net content columns, stock-unit filter. Item form: stock unit select grouped by kind, net content quantity plus unit (try only one of the two to see the both-or-neither error).
- [ ] Supplier parts (new nav entry): "10 bags per box" is always shown with its units; the live preview under the form; deactivate and reactivate, no delete.
- [ ] Purchases and Stock show quantities with units ("200 bags"). Quantities are decimal (Q19): in a purchase for QUE-150 (kilograms) try 12.5, 1.500, 2.1255, "12,5" and 0, and read the line under the field. Up to 3 decimals, and fractions also for bags and boxes, were approved on 2026-12-26 (Q19).

**E. Stock (`mockups/stock.html`)**
- [ ] Look at: overview with tier and stale badges, counts (negative blocked), adjustments (zero blocked, reason required), stockouts (ongoing).
- [ ] Decide: is the overview tab the right size for Sprint 2?

**F. Import wizard (`mockups/import.html`)**
- [ ] Look at: all four steps, error report with row, column, value, reason, "nothing corrected" wording, progress for large files, failed job with code, partial result, recent imports.
- [ ] Decide: Q3 partial import, Q15 limits.

**G. Status components (`mockups/components.html`)**
- [ ] Tier 0 to 4, INSUFFICIENT_DATA, stale, demoted, failed: are they loud enough?

## Not verified

I cannot open a browser or run scripts. The mockups were written to standard HTML, CSS and JavaScript and not executed. See the final section of `handoff-checklist.md` and the report for what to eyeball first (language switch on every page, dark mode contrast, dialog focus, narrow width).
