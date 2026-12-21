# Screen flows

Strings are keys in `copy/en.json` and `copy/es.json`. Roles: A admin, B buyer, P approver, V viewer. Edit rights = A and B. States every data screen implements: **loading**, **empty**, **error** (load failed, with code), **forbidden**, **offline**, **session expired**. Mockup file in brackets.

## Global rules

- **Layout**: skip link, top bar (logo and name, organisation name, EN|ES, account menu), left nav, `main`. Below 720px the nav collapses behind a menu button (`a11y.menu_open`). Landing page after login: Items (no dashboard in Sprint 2).
- **Nav by role**: Items, Suppliers, Sales, Purchases, Stock for all roles. Import only for A and B. Later sections are omitted (Q2).
- **Hidden vs disabled**: actions a role can never do are hidden and a notice states it (`common.read_only_notice`). Actions that are temporarily unavailable (offline) are `aria-disabled` and the offline banner explains why. Opening a record as P or V shows the same form read-only (fields disabled, no Save).
- **Default location**: history screens (sales, purchases, stock) show `common.default_location_note`; no location field exists in forms (one location per tenant, FR-B5). Items and suppliers are not location-owned.
- **Error display**: every failure shows human text plus `common.error_code` (and `common.request_id` for 5xx). Never an empty list in place of a failed load: load failure uses `state.load_failed_*` with Retry.
- **Offline**: banner `state.offline` (role status) at the top of main; write buttons `aria-disabled`; submitting a form still shows `err.network_error` with code so the user sees why nothing saved.
- **Session expired** (`token_expired`): `role="alertdialog"` over the page, not dismissible with Esc, focus in the password field, email prefilled read-only. Success returns to the same page with form values and scroll intact. Failure shows `err.login_failed` inside the dialog. Offering "go to login page" is not needed; the dialog is the re-login.
- **Forbidden**: page replaced by `state.forbidden_*` with code `forbidden`; also when a viewer opens Import by URL.
- **Not found / server error**: `state.not_found_*` (code `not_found`; also used for other-tenant records so existence is not revealed), `state.server_error_*` (code `server_error`, request id, Retry).
- **Formats**: numbers, money and dates via `Intl` in the user's language (`en-US`, `es-419`, Q9); money uses the tenant currency (Q8). Inputs for dates use the native date control; values travel as ISO.
- **Focus on navigation**: after route change, focus moves to `main` (tabindex -1) and the `h1` is announced; document title is "Page · App name".
- **No deletes (decided 2026-12-21, Q14)**: users never delete purchases, sales, counts, adjustments or stockouts; no Delete button or delete dialog exists. Corrections are edits or stock adjustments. History screens show `common.deletion_policy` with a `common.contact_support` link. Support may apply a soft delete (marked deleted, kept for audit, hidden from normal views). Items, suppliers and supplier parts are deactivated, never deleted.
- **Icons**: Material Symbols Outlined (list and accessible names in components.md). Icon-only buttons carry a tooltip and `aria-label`; text buttons keep their text. Status pills (Active, Inactive, Pending, Received, Ongoing) have no icon.
- **One control height**: buttons, icon buttons, inputs, selects, date fields and the language switch all use `--control-height`, so a toolbar row (search, filters, Clear filters) lines up. The search field is wide (flex 2, 380px basis) and its placeholder never truncates.
- **Mockup navigation**: every control with a destination navigates (sign in, forgot password, nav, account menu, New/Record buttons, Back, wizard steps). The review bar (language, theme, role, state, density, logo concept) persists across pages in `window.name` and `localStorage`, and keeps a visible link to the index and to the brand page.
- **Forms**: labels above fields, `*` plus visually hidden "required"; hints under the field linked by `aria-describedby`; errors under the field in text with an icon, `aria-invalid`; on submit with errors focus moves to the error summary (`role=alert`) whose items link to fields; no validation on blur for untouched fields; validation messages are cleared when the field changes. Unsaved changes: Back or Cancel opens `dialog.unsaved_*` with "Keep editing" focused.

## S2-01 Authentication [login.html]

**Login** (everyone). Logo and name (concept chosen on brand.html) and the EN|ES switch at the top of the card. Fields: email, password with an eye icon button (`visibility` / `visibility_off`, constant `aria-label` "Show password", `aria-pressed`, tooltip toggles). Actions, **centered**: Sign in, and "Forgot your password?" centered below it. In the mockup the fields are prefilled so Sign in goes through to Items; Error and Offline in the state switcher make it fail with the code. States: idle; submitting (button text `auth.signing_in`, `aria-disabled`); `login_failed` (generic, never says which field is wrong); `account_locked` (minutes from `retry_after`); `rate_limited` (seconds); server error; offline; arrived from session expiry (`auth.session_expired_notice`) or logout (`auth.logged_out_notice`). Errors appear in a banner above the form with role alert and the code. Focus: email on load; after a failed attempt focus goes to the banner, password is cleared and refocused is not forced. Order: skip link, language, email, password, show password, Sign in, Forgot password.

**Forgot password**: email field, Send instructions. Response is always `auth.reset_sent_*` for any well-formed email, so existence is never revealed; invalid format shows `val.email_invalid`. **Reset confirm** (from the email link): new password, confirm, hint with minimum length; server codes map to `val.password_*`; mismatch is `val.password_mismatch`; invalid or used token shows `err.reset_token_invalid` with a link to request a new one and the form disabled. Success returns to login with `auth.reset_done`. **Email** (`email.reset.*`): one button, plain-text fallback link, ignore notice, no data about the account.

**Change password** (any signed-in user, also without an organisation): current, new, confirm; `err.password_incorrect` on the current field; on success other sessions end (`pw.done`). Reached from the account menu or the no-organisation page.

**No active organisation** (`no_active_tenant`, 403 from every data call): title `tenant.none_title`, one reason line from `tenant.reason.<reason>`, body, code. Only two actions: Change password and Log out. No nav, no data calls. The reason is shown because the user is already authenticated and it tells them whom to contact.

**MFA placeholder (S2-02, provisional)**: after a correct password, if MFA is required, a "Verification code" step with a 6-digit field and "Use a recovery code" link; `err.mfa_code_invalid`. The final design is done in S2-02 and needs its own approval; step order and the Security review there may change this.

## S2-07 App shell [shell.html]

Purpose: frame for all screens. Data: user (email, role), tenant name, language. Actions: switch language (EN|ES buttons, `aria-pressed`, each with `lang` and full-name `aria-label`), account menu (signed-in-as header, Change password, Log out), nav. Account menu keyboard: Enter/Space/Down opens and focuses the first item, arrows cycle, Esc closes and returns focus, Tab closes. Language change applies at once without reload, is saved to the user (N1), and sets `<html lang>`. The language of server messages follows `Accept-Language`.

## S2-08 Items [items.html]

Who: all read; A and B create, edit, deactivate. Data (columns): SKU, name, unit of measure, pack size, status, tier (proposed, N11). List: search (SKU or name), status filter, sort on SKU, name, pack size, status, tier, pagination (5, 10, 25 per page), result count in a polite live region. Banners above the table: stale data and tier demotions when any item has them (NFR-1). Empty (no items at all): `items.empty_*` with New item and Import items for A and B; `common.empty_read_only` for P and V. Empty from filters: `common.no_results` and Clear filters.

Form fields and rules: SKU required, max 100, unique per tenant (`val.unique_sku`); name required, max 200; unit of measure required, max 20; pack size required whole number at least 1; active. Edit page also shows **Supplier parts** (supplier, MOQ, pack size, lead time, unit cost) with Add, Edit and Deactivate/Reactivate (status pill Active or Inactive; deactivate needs `is_active` on SupplierPart, api-needs N14); the dialog validates supplier required and unique per item, MOQ at least 1, pack size at least 1, lead time at least 0 (whole days), unit cost at least 0 (up to 4 decimals). Deactivate: confirmation `items.deactivate_title/body` (parts: `parts.deactivate_*`), focus on Cancel; reactivate needs no confirmation. Items and parts are never deleted. **Row actions are icon buttons** with tooltip and accessible name "Action: record name": Edit (`edit`; `visibility` for read-only roles), Deactivate (`block`), Reactivate (`check_circle`). The Status column is a text-only pill, no icon (green Active, grey Inactive).

Save: success returns to the list with toast `common.saved`; failure keeps the form, shows `err.server_error` or `err.network_error` with code and request id. Duplicate SKU is a field error. Focus: after Save, on the list heading; after dialog close, on the button that opened it.

## S2-08 Suppliers (same pattern, no mockup)

Columns: name, status. Fields: name required max 200 unique (`val.unique_supplier_name`), active. Detail lists "items this supplier sells" (read-only list of its parts with link to the item). Deactivate with confirmation `suppliers.deactivate_*`.

## S2-08 Sales (same pattern, no mockup)

Columns: date, item, quantity, unit price (optional), actions. Fields: date required, item required, quantity whole number at least 1, unit price optional at least 0. Several rows per day are allowed. Filters: item search, date range. No delete (Q14); support note shown. Location note shown.

## S2-08 Purchases [purchases.html]

Columns: ordered date, item, supplier, quantity, unit cost, total (computed, not stored), received date, status pill (Pending in amber when there is no received date, Received in green; derived, never stored). Filters: search item or supplier, status (pending or received), ordered date range. Fields: item, supplier, optional supplier part (must match item and supplier: `val.part_mismatch`), ordered date required, received date optional and not before ordered (`val.received_before_ordered`, shown on the received field and in the summary), quantity at least 1, unit cost at least 0. No delete: the only row action is Edit (icon).

## S2-08 Stock [stock.html]

Tabs (role tablist, arrows move, Home and End): **Overview**, **Counts**, **Adjustments**, **Stockouts**. Overview (read-only, small): active items with latest on-hand, as-of date, tier and data-status badges (proposed, N11), stale and demotion banners; items without a count say `stock.no_count`. Counts: item, count date, on hand (whole number at least 0, `val.stock_negative`), source, out-of-stock flag; one count per item and date (`val.unique_count`). Adjustments: item, date, change in units (signed whole number, never zero: `val.delta_zero`), reason required (`val.reason_required`), note up to 500; signed values display with + or - sign and text, never colour alone. Stockouts: item, start required, end optional and not before start; empty end shows the "Ongoing" badge; duplicate start for an item is `val.unique_stockout_start`.

## S2-09 Import wizard [import.html]

Who: A and B (others get Forbidden). Four steps with a stepper (`aria-current="step"`, not clickable); Back and Next are the only navigation.

1. **Choose data**: radio group (items, suppliers, supplier parts, sales, purchases, stock counts), template language select (default current UI language), Download CSV template, Download Excel template, Next.
2. **Upload**: Choose file button (also drag and drop, never required), accepted types and limits (`import.accepted`, values from the API, N6). States: idle; uploading (progress bar, percent); checking rows (done of total, `role=progressbar`, Cancel check, large-file note when more than 1,000 rows); file errors with code (`file_too_large`, `too_many_rows`, `wrong_type`, `unreadable`, `missing_columns`, `empty_file`, `upload_failed`) shown above the dropzone, stays on this step.
3. **Review**: counts read, valid, rejected; info line "Nothing is corrected automatically"; table of rejected rows (row, column, the value as found, reason; sortable, paginated) and **Download error report (CSV)**; preview of the first valid rows; primary action "Import N valid rows" (disabled with `import.no_valid` when none) and "Upload a different file". Commit is explicit; there is no auto-commit.
4. **Result**: job status `queued` then `running` (progress, note that leaving is safe), then one of: Completed, Completed with rejected rows (imported and rejected counts, error report download), Failed (danger banner, `job_failed` code, request id, "No rows were imported", Retry). Links: Go to the data, Start a new import.

Below the wizard: **Recent imports** (when, data, file, status, imported, rejected). When the latest job failed, a danger banner `banner.failed_job_*` sits above the table and on the Items screen (NFR-1). Keyboard: all controls native; focus after step change goes to the step heading; the progress region announces phase changes, not every percent.

## Status components (reusable) [components.html]

Tier badge `Tier N: name` (0 danger with INSUFFICIENT_DATA wording, 1 warning with "Low confidence", 2 to 4 info), stale badge, demotion badge ("Moved down from tier N"), failed badge, banners for stale data, demotions and failed jobs. Each has icon, text and a help string; none relies on colour. The machine status code `INSUFFICIENT_DATA` is exposed to assistive technology and on the detail view, while the visible label is localised.
