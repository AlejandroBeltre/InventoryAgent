# Sprint 2 design package

Status: **proposal, not approved.** Nothing here is built. The owner approves each screen in `docs/design/APPROVALS.md` (the owner register, maintained by the orchestrator and the owner, not by design). Per CLAUDE.md no frontend work, including `frontend/src/theme/`, starts on a screen until its row there is Approved, and an approval is only the human's own message or their approval on the design PR.

Scope: S2-01 (auth screens), S2-02 (MFA placeholder only), S2-07 (app shell, i18n), S2-08 (data screens), S2-09 (import wizard), plus reusable tier and INSUFFICIENT_DATA status components (FR-G2 style) for later.

## How to review (about 30 minutes)

1. Open `mockups/index.html` by double-clicking. No server, no internet needed.
2. On every page use the dark strip at the top: language (EN/ES), light/dark, role, state, density. Everything on the page changes for real.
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

1. **Calm.** Warm paper background, one deep-teal accent, no gradients, no glass, no decorative shadows. Cards are bordered, not floating.
2. **Dense where data is dense.** Tables are the product. Tabular numerals, comfortable default with compact option.
3. **Loud failure (NFR-1, rule 3).** INSUFFICIENT_DATA, failed jobs, stale data, tier demotions and load errors are never hidden, never shown as an empty list, and always carry text, icon and (for errors) a machine-readable code.
4. **Nothing is silently corrected.** The import review step says so on screen. Forms show server errors per field and in a summary.
5. **Accessible first.** WCAG 2.2 AA in both themes, full keyboard use, visible focus, no colour-only meaning.
6. **Two languages are equal.** Every string is keyed; the mockups render from the same keys in both languages; layouts tolerate Spanish being ~25% longer.
7. **Honest data.** Screens show only data the backend has or marks it "proposed" (see api-needs.md).

## Roles matrix per screen

Source: `backend/accounts/roles.py`. Data screens need VIEW to read and EDIT_DATA to change (admin, buyer). Approver and viewer are read-only on data in Sprint 2 (approver acts on proposals in a later sprint). N/A means not reachable.

| Screen | admin | buyer | approver | viewer |
|---|---|---|---|---|
| Login, reset, change password | yes | yes | yes | yes |
| No-active-organisation | any user without active membership | | | |
| Items, suppliers, supplier parts (list, detail) | read, create, edit, deactivate | read, create, edit, deactivate | read | read |
| Sales, purchases | read, create, edit, delete | read, create, edit, delete | read | read |
| Stock: overview, counts, adjustments, stockouts | read, create, edit, delete | read, create, edit, delete | read | read |
| Import wizard and recent imports | yes | yes | forbidden (403 page) | forbidden (403 page) |
| MFA step | provisional (S2-02: required for approvers, optional for all if tenant setting) | | | |

The elevated-approver flag changes nothing on these screens.

## Navigation map

```
Login ── Forgot password ── Reset confirm (link in email)
   └─ (S2-02) Verification code
   └─ No active organisation (logout, change password still available)
App shell  [top bar: wordmark, organisation name, EN|ES, user menu]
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
- [ ] Palette (teal on warm paper), type, density. Light and dark. Decide Q11, Q12.
- [ ] Wordmark placeholder and app name.
- [ ] Switch language: is every string Spanish, natural, and consistently "usted" (Q1)?

**B. Login, reset, no organisation (`mockups/login.html`)**
- [ ] Look at: wrong password message (generic), lockout and rate-limit messages with codes, reset request (same answer for any email), reset confirm errors, the "no active organisation" page (logout and change password present), session-expired dialog, MFA placeholder.
- [ ] Decide: Q7 session expiry, Q16 lockout wording, Q1.

**C. App shell (`mockups/shell.html`)**
- [ ] Look at: sidebar by role, tenant name, user menu, language switch placement, offline banner, 403, 404, 500 with code, load failed, narrow window.
- [ ] Decide: Q2 later sections, Q6 language switch, Q8 currency, Q9 formats.

**D. Items (`mockups/items.html`) and Purchases (`mockups/purchases.html`)**
- [ ] Look at: search, sort, filters, pagination, empty state, form errors (try empty SKU, pack size 0, received before ordered), deactivate confirmation, supplier part dialog, read-only view as viewer, tier badge column.
- [ ] Decide: Q4 hidden vs disabled, Q5 who edits, Q14 deletion, default-location note.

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
