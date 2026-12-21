# Open questions for the owner

The SOW does not decide these. Each has a recommendation; the mockups and copy follow the recommendation so you can see it, and switching is cheap unless noted. Tell me (or write in the PR) which option you choose.

## Decisions I applied that you must confirm

| # | Question | Options | Recommendation (applied) |
|---|---|---|---|
| Q1 | Spanish register: tú or usted | A. usted. B. tú. C. impersonal infinitives ("Ingresar correo") | **A, usted.** B2B tool that handles approvals and money; usted is the safe default in Dominican and wider Latin American business software. Applied everywhere ("Ingrese", "Su sesión"). Changing later means editing es.json only. |
| Q2 | Later sections (review queue, settings, users, audit) in the navigation now | A. Omit until they ship. B. Show as disabled with a "coming later" tag. C. Show a static roadmap page | **A, omit.** Disabled items look broken, add tab stops and need copy in two languages that will change. Nav has reserved slots in the layout, so nothing moves when they ship. Cost: the owner sees only Sprint 2 scope in the mockups. |
| Q3 | Partial import vs all-or-nothing on rows with errors | A. Import the valid rows, reject the invalid ones (matches S2-05 Done-when). B. Block the whole file if any row is invalid. C. Let the user choose per upload | **A**, with a mandatory review step stating "X will be imported, Y will be rejected, nothing is corrected" and a downloadable error file. Needs your OK because it means a file can be half-imported. The commit job itself must be atomic (api-needs). |
| Q4 | Which actions are hidden vs disabled for read-only roles | A. Hide actions the role can never do, show a read-only notice. B. Show everything, disabled. C. Hide, no notice | **A.** Hidden controls cannot be mis-clicked or tab-stopped; the notice explains why. Disabled is used only for temporary conditions (offline, saving). |
| Q5 | Who may edit sales, purchases, counts, adjustments | `roles.py` says EDIT_DATA covers "items, suppliers, imports, adjustments". FR-B2 adds sales, purchases, stock. A. Treat all of them as EDIT_DATA (admin, buyer). B. Add a separate action | **A** assumed. Approver and viewer are read-only on data screens. Confirm with backend-dev (api-needs N9). |
| Q6 | Where the language switch lives | A. Visible two-button switch in the top bar (and on the login card). B. Only inside the user menu. C. Settings page | **A.** One click, available before login, per-user preference saved to the account after login (api-needs N1). |
| Q7 | Session expiry announcement | A. Modal "alertdialog" asking for the password again in place, unsaved form data kept. B. Redirect to login with a notice. C. Countdown warning before expiry | **A.** Short-lived access tokens refresh silently; only when the rotating refresh token fails does the dialog appear. No idle countdown (the SOW sets no idle timeout). If you want an idle timeout, that is a new requirement. |
| Q8 | Currency | The data model has no currency field (single currency in the MVP). The UI still needs a code to format money. A. Tenant setting `currency_code` (proposed, default chosen at onboarding). B. Build-time constant. C. Show bare numbers with no symbol | **A.** Mockups use DOP as an example. Needs a backend field or setting (api-needs N2). |
| Q9 | Locale formats | UI language is en or es; formatting uses Intl. A. `en-US` and `es-419`. B. `en-US` and a per-tenant Spanish locale (es-DO, es-MX). C. Let the user pick a number format | **A.** I could not verify the exact separators `es-419` yields in every browser; check in the mockups. Dates are always entered as the native date field and shown with `Intl` medium dates; exports and imports always use ISO `YYYY-MM-DD`. |
| Q10 | Density | A. Comfortable default with a compact toggle. B. Compact only. C. Comfortable only | **A.** Data tables benefit from compact; default comfortable for accessibility. Toggle stored per user. |
| Q11 | Dark mode | The SOW does not require it. A. Ship tokens for both, UI toggle in user menu (system by default). B. Light only | **A.** Tokens are done and contrast-checked in both; the cost is testing every screen twice. Drop to B if you want less test scope. |
| Q12 | Palette direction and logo (revision 2, after your feedback that teal was boring) | A. Ink-slate neutrals with a cobalt primary and a brass accent in the logo (what the mockups use now). B. Previous teal on warm paper. C. Your own brand colours | **A.** Three logo concepts are on `mockups/brand.html`; concept A "Stack" is recommended: three layers read as stock, the top layer in brass reads as the one decision, it stays legible at 16 px, and it has a one-colour version. The concept you click there is used in the header, the login card and the favicon on every page. Status colours (red, amber, green) stay clearly apart from the cobalt. Still **your decision**. |
| Q12b | **Brand name (OPEN)** | The working name is "Motor de Decisiones de Inventario" / "Inventory Decision Engine". No acronym is used anywhere (the earlier abbreviation was removed on your request). | Choose a brand name when ready. The logo wordmark and `app.name` are one copy key each, so the swap is a one-line change in each language. |
| Q17 | **Units of measure and pack size (PENDING DECISION, not changed)** | You asked whether items should have traditional units (kg, lb, oz...) and what "pack size" counts (10 of what?). The orchestrator will bring the data-model decision. | The mockups keep the current columns (unit of measure as free text, pack size as a whole number) unchanged. When decided, the Items form, list columns, supplier part fields, import templates and copy (`field.uom`, `field.pack_size`, `hint.pack_size`) are updated together. |
| Q18 | Icon font | Owner-approved exception to "no external resources": the mockups load Material Symbols (Outlined) from Google Fonts. The real app must self-host it (Apache-2.0; frontend-dev adds it as a flagged dependency) so no third party is contacted at runtime | Self-host. Icons always have text alternatives; the mockups fall back to text if the font cannot load. |
| Q13 | Language names in the switcher | A. Native names ("English", "Español"). B. Codes (EN, ES) | **A in the menu, B (EN/ES) as the compact top-bar buttons**, each with `lang` and a full accessible name. |
| Q14 | **DECIDED 2026-12-21: no deletes in the UI** | Owner decision. Users cannot delete purchases, sales, stock counts, adjustments or stockouts, even with an audit event, because the owner considers it unethical. Corrections are made by editing the record or by a stock adjustment. If a client really needs a record removed they contact support (the product team), who review it and normally apply a **soft delete** (record marked deleted, kept for audit, hidden from normal views). Items and suppliers are deactivated, never deleted. Supplier parts are deactivated too (needs a new `is_active` on SupplierPart, api-needs N14). | Applied in every mockup: no Delete buttons or delete dialogs; history screens show the helper line "To remove a record, contact support." with a "Contact support" link (placeholder `mailto:`). Soft delete itself is a backend and support-tool matter, outside these screens. |
| Q15 | Import limits | File size and row cap are not in the SOW. Mockups show 10 MB and 50,000 rows as placeholders | Decide the real limits with backend-dev; the UI reads them from the API (api-needs N6). |
| Q16 | Email verification on login lockout | Showing "account locked" can reveal that an email has an account. A. Apply the same lockout counter to unknown emails so the message is not an oracle. B. Show the same generic message always | **A**, requested of backend/security in api-needs N3. UI is written for either. |

## Which statuses exist (answer to "what other states do we handle?")

Each screen has its own, separate concept. They are not one global status.

| Where | States | Where they come from |
|---|---|---|
| Items, suppliers (column "Status") | **Active, Inactive** only | `is_active` on the model. Plain pill, no icon: green Active, grey Inactive. |
| Supplier parts | Active, Inactive (proposed, N14) | New `is_active` field requested. |
| Items, "Tier" column | Calibration tier 0 to 4, plus warnings: Insufficient data (INSUFFICIENT_DATA, tier 0), Low confidence (tier 1), Stale data, Moved down from tier N, Not evaluated yet | Forecasting engine (FR-C5, NFR-1). A different concept from Status: it describes how much history exists and whether it is fresh, not whether the record is enabled. |
| Purchases | **Pending** (no received date) and **Received** | Derived from `received_date`; not stored. |
| Stock counts | Normal, or flagged "Out of stock on this date" (`is_stockout`); source Count or System snapshot | Model fields. |
| Stockouts | Closed (has end date) or **Ongoing** (no end date) | Derived from `end_date`. |
| Import jobs | Queued, Running, **Completed**, **Completed with rejected rows**, **Failed** | Job status from the import engine (S2-05); the user-facing names for succeeded, partial and failed. |

Plain statuses (Active, Inactive, Pending, Received, Ongoing) use text-only pills. Only loud conditions (failures, rejections, INSUFFICIENT_DATA, stale, demotion) carry an icon.

## Things I could not decide from the SOW or code

- Supplier parts have no `is_active` field today. Per the no-delete decision (Q14) the design deactivates them, which needs the field (api-needs N14); until it exists, the mockup shows the intended behaviour.
- No sign-up flow is designed. Accounts are created by an administrator (or the Django admin) per the owner's note. A user-management screen belongs to FR-G4, a later sprint.
- Idle timeout, password expiry and "remember me" are not designed (not in the SOW).
- Stockouts have no import in S2-05 (items, suppliers, supplier parts, sales, purchases, stock only). The wizard follows that.
