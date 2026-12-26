# Components

All colours, sizes and motion come from `tokens.json`. Every component works with keyboard, shows a 3px focus ring and respects `prefers-reduced-motion`. Visual reference: `mockups/components.html` and `mockups/app.css`.

| Component | Variants and states | Rules and accessibility |
|---|---|---|
| **Button** | primary, secondary (outline), danger, quiet; **one height** (`--control-height`, 40px, 34px compact) shared with inputs, selects and date fields; icon-only variant is a square of the same size; states default, hover, focus, active, disabled, busy | Native `button`. Label is text, never icon only. Disabled uses `aria-disabled="true"` (stays focusable) when the reason must be readable, with the reason in nearby text; hidden when the role can never use it. Busy: label changes ("Saving…") and the button is `aria-disabled`. Danger is used only for irreversible or lossy actions and never as the default focus in a confirmation. |
| **Text input, number, textarea** | default, focus, filled, error, disabled, read-only | Visible label above. Height 40px. Numbers are `type=text` with `inputmode` and own validation so messages are localised and consistent (no browser tooltips). Hint and error linked by `aria-describedby`; error has icon and text and `aria-invalid`. Required: `*` plus "required" for screen readers. |
| **Select** | same | Native `select` with empty option "\u2014". Native keeps keyboard and mobile behaviour. |
| **Date field** | same | Native `input type=date` (value ISO). Cross-field rules (received not before ordered) are validated on submit and the message is attached to the later field. |
| **Checkbox, radio** | default, checked, disabled, error | 20px, label is the click target, hint linked. Radio groups are in a `fieldset` with `legend`. |
| **Password field** | masked, shown | Eye icon button (`visibility` / `visibility_off`) beside the input: constant `aria-label`, `aria-pressed`, tooltip that names the next action. Paste allowed. |
| **Data table** | loading, empty, filtered-empty, error, sorted | `table` with `caption` (visually hidden), `th scope=col`, sortable headers are buttons with `aria-sort`, numbers right-aligned with tabular figures, row actions are real buttons with the record name in a visually hidden suffix. Horizontal scroll wrapper is focusable and labelled. Row height 48px (36px compact). Result count in a polite live region. |
| **Pagination** | first, middle, last | Previous and Next buttons with `aria-disabled` at ends, "Page X of Y", rows-per-page select (5, 10, 25 in mockups; real default to be set). |
| **Search and filters** | with value, cleared | Search input with a leading `search` icon, visible label and a short placeholder, wide (flex basis about 380px, max 560px) so it is never cut off in EN or ES; Clear filters is an icon-plus-text button (`filter_alt_off`) of the same height as the inputs on its row; filters are selects or date fields; Clear filters button appears when any filter is active; every change resets to page 1 and keeps focus. |
| **Tabs** | selected, focus | `role=tablist`, roving tabindex, arrows, Home, End; the panel is `role=tabpanel` labelled by its tab. |
| **Form block** | pristine, dirty, errors, saving, server error | Summary banner on submit with count and links; first focus on the summary. Server errors that are not field errors show as a danger banner with code. |
| **Dialog** | confirm (deactivate, discard changes), form (supplier part), alert (session expired, non-dismissible); no delete confirmations exist (Q14) | Native `dialog` opened modally: focus trapped, Esc closes (not for session-expired), focus returns to the opener. `aria-labelledby` the title. Destructive confirm: focus on Cancel, action button is danger. |
| **Toast** | success, info | Bottom centre, 4 seconds, `role=status`, never the only record of a failure (failures use banners). Not used for errors. Hover or focus does not need to pause because content is also visible elsewhere (list updated). |
| **Banner** | danger, warning, success, info | Icon, optional title, text, optional code and actions. Danger and failure use `role=alert`; others `role=status`. Not auto-dismissed. Used for offline, load failures, read-only notice, stale data, demotions, failed jobs. |
| **Status pill** | success (Active, Received), neutral (Inactive), warning (Pending, Ongoing) | Text only, no icon, used for plain record states. Colour plus the word. |
| **Status badge** | success, warning, danger, info, neutral | Pill with icon glyph and text, for loud conditions (failed, rejected, INSUFFICIENT_DATA, stale, demoted, tier). Never colour only. Optional `title` help; the help text must also be reachable on the detail view, since `title` is not keyboard accessible. |
| **Tier badge** | Tier 0 (danger, "Insufficient data" plus hidden INSUFFICIENT_DATA), 1 (warning, plus Low confidence), 2 to 4 (info), stale (warning), demoted (warning), not evaluated (neutral) | Reusable for FR-G2 and later screens. Props: tier 0 to 4, stale (bool), last data date, demoted-from tier. Renders the combined badges. |
| **Stepper** | current, done, upcoming | Ordered list, `aria-current="step"`, hidden text for completed and current. Not interactive. |
| **File upload** | idle, drag-over, uploading, checking, error | Button is the primary control; dropzone is an extra. Hidden native file input triggered by the button. Progress as `role=progressbar` with value, text updates on phase change, not every percent. Errors list the file code. |
| **Progress** | determinate | Native `progress` inside a labelled progressbar; text equivalent next to it. |
| **Empty state** | no data, no results, read-only | Title (what is missing), one sentence (why it matters and the next action), primary button only if the role may act. |
| **Skeleton** | loading | `aria-hidden` shapes plus a visually hidden status text; container `aria-busy`. No shimmer under reduced motion (opacity pulse becomes static). |
| **Account menu** | closed, open | Button `aria-haspopup=menu`, `aria-expanded`; items `role=menuitem`; arrow keys, Esc, Tab closes. |
| **Language switch** | EN or ES pressed | Two toggle buttons with `aria-pressed`, `lang` on each, full-language accessible names. |
| **Nav** | default, current, narrow (collapsed) | `nav` with label, `aria-current="page"` plus a brass marker on the left edge and an icon per item, items are links. Narrow: menu button with `aria-expanded` and `aria-controls`. |
| **Logo** | symbol plus wordmark, symbol only (header on narrow widths, favicon), monochrome | Inline SVG, system-font wordmark from `app.name`, never an image of text. Concept A "Stack" recommended (see `mockups/brand.html`). Decorative next to the visible name (`aria-hidden`); the lockup SVG has `role=img` and the name as label. |

## MFA components

| Component | Spec |
|---|---|
| **Digit code input** | Six single-digit boxes in a `role=group` with a hidden group label; each box has its own `aria-label` ("Digit 3 of 6"), `inputmode=numeric`, `maxlength=1`; first box `autocomplete=one-time-code`. Auto-advance on input, Backspace goes back, arrows move, paste distributes, sixth digit auto-submits; a visible submit button is always present. Error state sets `aria-invalid` on all boxes and moves focus to the error banner; boxes are cleared and the first is refocused for a retry. Box height is the shared control height; width 44px. Disabled when locked. |
| **Recovery code field** | One text field, monospace, placeholder XXXX-XXXX-XXXX-XXXX, accepts with or without dashes, case-insensitive. Never says whether a wrong value was meant as a TOTP or a recovery code. |
| **QR and setup key** | QR drawn client-side from `otpauth_uri` (inline SVG or canvas, dark squares on a white tile in both themes for scanner contrast) with a text alternative; the setup key is shown in groups of four beside a Copy key button and a warning to keep it private; the setup link sits in a collapsed details element. Never log or store the key. |
| **Recovery codes list** | Ordered list of 10 codes, monospace, two columns; actions Copy all, Download as text file, Print (print stylesheet hides everything but the codes); a warning that they are shown once; a required checkbox before Continue. After leaving the screen the codes are cleared from memory. |
| **Step-up dialog** | `alertdialog` with title, validity window text, one code field (TOTP or recovery), Verify and continue, Cancel; error banner with code; lockout disables the field; focus returns to the opener on cancel and the action continues on success. Reusable for any sensitive action. |
| **One-time link** | Read-only monospace field with a primary Copy link button, who it is for and until when, a warning that it is shown once, and how to hand it over. Focus starts on Copy link. Cleared from memory when the dialog closes; never logged. |
| **Password confirmation dialog** | Used by create link and reset. Effects first, then "Your password", then the action. Reset is an `alertdialog` with focus on Cancel and a danger button; errors appear in a banner with the code and the password is cleared. |
| **MFA status** | Status pill (On, Off, Setup started), required-by-organisation banner with reason, recovery codes remaining with a warning at 3 or fewer. |

## Unit components (Q17)

| Component | Spec |
|---|---|
| **Unit select** | Native `select` with `optgroup` per kind (Weight, Volume, Count, Packaging; labels `unit.kind.*`). Option text is the singular unit name, with the abbreviation for weight and volume ("Pound (lb)"). Variants: all kinds (stock unit), weight and volume only (net content unit), packaging only (pack unit). Empty option "—". Names are copy keys by unit code, not free text. |
| **Quantity with unit** | A number always followed by the unit name in the right plural ("1 bag", "200 bags"). Number is tabular, unit is plain text; right-aligned columns keep the unit with the number. Never a bare quantity. |
| **Quantity field** | Text input with `inputmode=decimal`, up to 3 decimals (a setting, not a fixed text), decimal point only. Under it the read-back line ("Reads as 12.5 kilograms.", `aria-live=polite`, empty until the item is chosen and the number is valid), then the hint, then the error. Refuses, never rounds. |
| **Net content label** | Quantity plus abbreviation ("5 lb", "454 g"); a dash when not set. |
| **Pack label** | "{N} {stock unit} per {pack unit}" ("10 bags per box" / "10 bolsas por caja"); the stock unit follows the plural of N, the pack unit is singular. Used in lists, purchase part pickers and the live preview line on the part form. If either side is unknown it is never shown as a bare number. |

## Icons

Font: Material Symbols Outlined, weight 400, fill 0, 20px (Apache-2.0). Mockups load it from Google Fonts (owner-approved exception); the real app self-hosts it. Glyphs are `aria-hidden`; the name below is the accessible text. "Record" is the row's item or supplier name.

| Purpose | Symbol | Accessible label EN | Accessible label ES |
|---|---|---|---|
| Show or hide password | `visibility` / `visibility_off` | Show password (pressed state, tooltip "Hide password") | Mostrar contraseña (presionado; tooltip "Ocultar contraseña") |
| Edit a record | `edit` | Edit: Record | Editar: Registro |
| View a record (read-only roles) | `visibility` | View: Record | Ver: Registro |
| Deactivate | `block` | Deactivate: Record | Desactivar: Registro |
| Reactivate | `check_circle` | Reactivate: Record | Reactivar: Registro |
| Clear filters (icon plus text) | `filter_alt_off` | Clear filters | Borrar filtros |
| Search (decorative, in field) | `search` | label "Search" on the field | etiqueta "Buscar" en el campo |
| Sort: none, ascending, descending | `swap_vert`, `arrow_upward`, `arrow_downward` | state via `aria-sort`; header button text is the column name | estado por `aria-sort`; el texto del botón es el nombre de la columna |
| New record (icon plus text) | `add` | New item, Record purchase, Add supplier part | Nuevo artículo, Registrar compra, Agregar parte del proveedor |
| Upload file | `upload_file` | Choose file | Elegir archivo |
| Download | `download` | Download CSV template, Download error report | Descargar plantilla CSV, Descargar informe de errores |
| Back | `arrow_back` | Back | Atrás |
| Previous and next page | `chevron_left`, `chevron_right` | Previous, Next | Anterior, Siguiente |
| Language | `language` | group label "Language" | etiqueta de grupo "Idioma" |
| Create one-time link, reset verification (icon plus text) | `link`, `lock_reset` | Create one-time link: Email, Reset: Email | Crear enlace de un solo uso: Correo, Restablecer: Correo |
| Team verification (navigation) | `admin_panel_settings` | Team verification | Verificación del equipo |
| Account menu | `account_circle`, `expand_more` | Account menu | Menú de cuenta |
| Change password, log out | `password`, `logout` | Change password, Log out | Cambiar contraseña, Cerrar sesión |
| Open navigation (narrow) | `menu` | Open navigation menu | Abrir el menú de navegación |
| Nav items | `inventory_2`, `local_shipping`, `point_of_sale`, `shopping_cart`, `warehouse`, `upload_file` | Items, Suppliers, Sales, Purchases, Stock, Import (visible text) | Artículos, Proveedores, Ventas, Compras, Inventario, Importar (texto visible) |
| Banner and badge severity | `error`, `warning`, `check_circle`, `info` | the title and text carry the meaning | el título y el texto llevan el significado |

Why these: `block` for deactivate (universally read as "turn off", and distinct from `visibility_off`, which the password toggle uses); `check_circle` for reactivate (turn on); `edit` is the standard pencil. Fallback: if the font cannot load, icon-only buttons show their short text label.
