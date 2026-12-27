# Copy

`en.json` and `es.json` hold every user-facing string for the Sprint 2 screens, emails and error messages. The two files have the same keys in the same order. A frontend test must fail if a key exists in one and not the other, or if a `t()` call uses a key that is not in both (S2-07 Done-when).

## Conventions

- **Flat keys**, dot-separated: `area.name`. Configure i18next with `keySeparator: false` and `nsSeparator: false`.
- **Areas**: `app`, `a11y`, `common`, `role`, `nav`, `shell`, `user`, `lang`, `state` (global states), `err` (error codes), `auth`, `pw`, `tenant`, `mfa`, `email`, `field`, `hint`, `val` (validation), `dialog`, `history`, `toast`, `items`, `parts`, `suppliers`, `sales`, `purch`, `stock`, `source`, `reason`, `import`, `badge`, `banner`.
- **Error codes**: `err.<code>` where `<code>` is the machine-readable code the API returns (proposed in api-needs.md): `login_failed`, `account_locked`, `rate_limited`, `token_expired`, `no_active_tenant`, `forbidden`, `not_found`, `server_error`, `network_error`, `validation_error`, `in_use`, `password_incorrect`, `reset_token_invalid`, `mfa_code_invalid`. Field validation codes map to `val.<code>`. Import row codes map to `import.row.<code>`; file-level import errors to `import.err.<code>`; job statuses to `import.status.<status>`. The UI always shows the code too (`common.error_code`). If the API sends a code with no key, show the server message verbatim and the code, and log it (never hide it).
- **Placeholders**: `{name}`. **Plurals**: ICU `{count, plural, one {# item} other {# items}}`, using only `one` and `other` and no nested placeholders inside plural branches. Needs an ICU plugin for react-i18next (`i18next-icu`, MIT, uses `intl-messageformat`, BSD-3-Clause). Flag both in the PR per rule 6; licences to be verified by the PR author.
- **Spanish**: neutral Latin American, **usted** throughout (decision Q1 in open-questions.md). Imperatives in the usted form ("Ingrese", "Revise"), "su" for possessives, no voseo, no "vosotros". "Artículo" for item, "Inventario" for stock, "quiebre de stock" for stockout, "Nivel" for tier, "Parte del proveedor" for supplier part. Sentence case for buttons and titles. Spanish runs about 25 percent longer than English; do not set fixed widths.
- **Tone**: plain, specific, no blame. Every error says what happened and what to do. Never "oops". Failure messages that mean "nothing was saved" say so.
- **Language names** in the switcher are never translated (`lang.en` is "English" in both files, `lang.es` is "Español").
- **Dates, numbers, money** are never in strings; use `Intl` formatters. Dates typed in imports are always `YYYY-MM-DD` (Spanish copy says `AAAA-MM-DD`).
- **No string is built by concatenation.** Whole sentences with placeholders, so word order can differ per language.

## Revision 2 changes (2026-12-21)

Removed (no deletes in the UI, Q14): `common.delete`, `history.delete_title`, `history.delete_body`, `toast.deleted`, `parts.delete_title`, `parts.delete_body`, `err.in_use`. Added: `common.deletion_policy`, `common.contact_support`, `parts.deactivate_title`, `parts.deactivate_body`. Renamed: `purch.status_open` is now `purch.status_pending` ("Pending" / "Pendiente"). Shortened: `purch.search_placeholder` ("Search item or supplier" / "Buscar artículo o proveedor"). The key set remains identical in both files.

## Revision 3 changes (units and MFA)

Units: removed `field.uom`, `field.pack_size`, `hint.pack_size`; added `field.stock_unit`, `field.net_content*`, `field.units_per_pack`, `field.pack_unit`, `field.pack`, the hints, `val.net_content_both`, `val.positive_number`, `val.invalid_unit`, `val.net_content_unit_kind`, `unit.kind.*`, one plural-aware `unit.<code>` per unit (18) plus `unit.<code>.abbr` for weight and volume, `pack.label` ("{qty} {stockUnit} per {packUnit}" / "por"), `net.label`, `nav.supplier_parts`, `parts.*` list strings, `import.row.invalid_unit`, `import.row.net_content_both`. The UI composes pack labels from these keys by unit code; the API's `pack_label` is the fallback. MFA: `mfa.*` (verify, enrolment, recovery codes), `stepup.*`, `security.*`, `user.security`, and error codes `err.invalid_mfa_code` (renamed from `err.mfa_code_invalid` to match the backend code), `err.mfa_challenge_expired`, `err.mfa_challenge_invalid`, `err.mfa_required_relogin`, `err.token_revoked`, `err.mfa_already_enabled`, `err.mfa_not_enabled`, `err.mfa_no_pending_enrolment`, `err.mfa_required_by_policy`, `err.step_up_required`. Spanish keeps usted.

## Revision 4 changes (decimals and S2-26)

Decimals: the quantity hints take `{decimals}`; `field.on_hand` and `field.delta` now say quantity, not units; added `hint.quantity_reads_as`, `val.decimal_format`, `val.max_decimals`, `val.max_quantity`, `import.decimal_note`, `import.row.decimal_format`, `import.row.max_decimals`, `import.row.positive_number`, `import.row.max_quantity`. `val.integer`, `val.min_integer` and `import.row.not_integer` remain for lead time. S2-26: new area `team.*`; `mfa.link_*`, `mfa.replace_*`, `mfa.back_to_signin`, `security.replace_lost`, `security.required_reason.admin_reset`, `security.required_reason.role_admin`, `nav.group_admin`, `nav.team`, and `err.*` for the new codes; `security.replace_body` rewritten. "One-time link" ("enlace de un solo uso") is always the administrator's link; "setup link" stays the otpauth link. In Spanish the reset effects say "esta persona", because "su" could mean the administrator.

## Revision 5 changes (unit codes, 2026-12-26)

The `unit.<code>` keys now use the API's codes (`backend/catalog/units.py`): `unit`, `dozen`, `bag`, `sack`, `box`, `bottle`, `can`, `pack`, `bar`, `jar`, `ml`, `l` instead of the design's own (`unidad`, `docena`, `bolsa`, ...). The approved words did not change. Added `unit.fl_oz` and `unit.fl_oz.abbr`, a unit the API has and the design missed; the words are the ones the API already uses.

## Revision 6 changes (import wizard, S2-09)

Added for states that the import API has and the design missed: `import.status.checking`, `import.status.ready`, `import.status.cancelled`, `import.status.expired`, `import.stalled`, `import.blank_rows`. A job that waits for its check uses `import.status.queued`. Approval: see `../APPROVALS.md`.

## What is not here

- Import template column headers (CSV/Excel). The backend (S2-05) owns them in Spanish and English; see api-needs.md N5.
- Strings for suppliers and sales exist (`suppliers.*`, `sales.*`) but have no mockup screen yet.
- PDFs: none in Sprint 2.
- `mock.*` keys exist only in `mockups/copy.js` for the review controls; they are not product copy.

## The mockups mirror

Browsers block loading local JSON from `file://`, so `mockups/copy.js` holds the same strings as a script. Rule: every key in `copy.js` (except `mock.*`, and not including `suppliers.*` and `sales.*`) has the identical value as in the JSON files. The designer keeps them in sync by hand; frontend-dev does not use `copy.js`.
