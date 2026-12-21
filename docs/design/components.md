# Components

All colours, sizes and motion come from `tokens.json`. Every component works with keyboard, shows a 3px focus ring and respects `prefers-reduced-motion`. Visual reference: `mockups/components.html` and `mockups/app.css`.

| Component | Variants and states | Rules and accessibility |
|---|---|---|
| **Button** | primary, secondary (outline), danger, quiet; sizes 40px and 32px (small); states default, hover, focus, active, disabled, busy | Native `button`. Label is text, never icon only. Disabled uses `aria-disabled="true"` (stays focusable) when the reason must be readable, with the reason in nearby text; hidden when the role can never use it. Busy: label changes ("Saving…") and the button is `aria-disabled`. Danger is used only for irreversible or lossy actions and never as the default focus in a confirmation. |
| **Text input, number, textarea** | default, focus, filled, error, disabled, read-only | Visible label above. Height 40px. Numbers are `type=text` with `inputmode` and own validation so messages are localised and consistent (no browser tooltips). Hint and error linked by `aria-describedby`; error has icon and text and `aria-invalid`. Required: `*` plus "required" for screen readers. |
| **Select** | same | Native `select` with empty option "\u2014". Native keeps keyboard and mobile behaviour. |
| **Date field** | same | Native `input type=date` (value ISO). Cross-field rules (received not before ordered) are validated on submit and the message is attached to the later field. |
| **Checkbox, radio** | default, checked, disabled, error | 20px, label is the click target, hint linked. Radio groups are in a `fieldset` with `legend`. |
| **Password field** | masked, shown | Show/hide button with `aria-pressed` and a label that names the state. Paste allowed. |
| **Data table** | loading, empty, filtered-empty, error, sorted | `table` with `caption` (visually hidden), `th scope=col`, sortable headers are buttons with `aria-sort`, numbers right-aligned with tabular figures, row actions are real buttons with the record name in a visually hidden suffix. Horizontal scroll wrapper is focusable and labelled. Row height 48px (36px compact). Result count in a polite live region. |
| **Pagination** | first, middle, last | Previous and Next buttons with `aria-disabled` at ends, "Page X of Y", rows-per-page select (5, 10, 25 in mockups; real default to be set). |
| **Search and filters** | with value, cleared | Search input with visible label; filters are selects or date fields; Clear filters button appears when any filter is active; every change resets to page 1 and keeps focus. |
| **Tabs** | selected, focus | `role=tablist`, roving tabindex, arrows, Home, End; the panel is `role=tabpanel` labelled by its tab. |
| **Form block** | pristine, dirty, errors, saving, server error | Summary banner on submit with count and links; first focus on the summary. Server errors that are not field errors show as a danger banner with code. |
| **Dialog** | confirm, form, alert (non-dismissible) | Native `dialog` opened modally: focus trapped, Esc closes (not for session-expired), focus returns to the opener. `aria-labelledby` the title. Destructive confirm: focus on Cancel, action button is danger. |
| **Toast** | success, info | Bottom centre, 4 seconds, `role=status`, never the only record of a failure (failures use banners). Not used for errors. Hover or focus does not need to pause because content is also visible elsewhere (list updated). |
| **Banner** | danger, warning, success, info | Icon, optional title, text, optional code and actions. Danger and failure use `role=alert`; others `role=status`. Not auto-dismissed. Used for offline, load failures, read-only notice, stale data, demotions, failed jobs. |
| **Status badge** | success, warning, danger, info, neutral | Pill with icon glyph and text. Never colour only. Optional `title` help; the help text must also be reachable on the detail view, since `title` is not keyboard accessible. |
| **Tier badge** | Tier 0 (danger, "Insufficient data" plus hidden INSUFFICIENT_DATA), 1 (warning, plus Low confidence), 2 to 4 (info), stale (warning), demoted (warning), not evaluated (neutral) | Reusable for FR-G2 and later screens. Props: tier 0 to 4, stale (bool), last data date, demoted-from tier. Renders the combined badges. |
| **Stepper** | current, done, upcoming | Ordered list, `aria-current="step"`, hidden text for completed and current. Not interactive. |
| **File upload** | idle, drag-over, uploading, checking, error | Button is the primary control; dropzone is an extra. Hidden native file input triggered by the button. Progress as `role=progressbar` with value, text updates on phase change, not every percent. Errors list the file code. |
| **Progress** | determinate | Native `progress` inside a labelled progressbar; text equivalent next to it. |
| **Empty state** | no data, no results, read-only | Title (what is missing), one sentence (why it matters and the next action), primary button only if the role may act. |
| **Skeleton** | loading | `aria-hidden` shapes plus a visually hidden status text; container `aria-busy`. No shimmer under reduced motion (opacity pulse becomes static). |
| **Account menu** | closed, open | Button `aria-haspopup=menu`, `aria-expanded`; items `role=menuitem`; arrow keys, Esc, Tab closes. |
| **Language switch** | EN or ES pressed | Two toggle buttons with `aria-pressed`, `lang` on each, full-language accessible names. |
| **Nav** | default, current, narrow (collapsed) | `nav` with label, `aria-current="page"`, items are links. Narrow: menu button with `aria-expanded` and `aria-controls`. |
