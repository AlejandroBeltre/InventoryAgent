# Accessibility

Target: WCAG 2.2 level AA. Thresholds: normal text 4.5:1; large text (18.66px bold or 24px regular and up) and UI component boundaries or state indicators 3:1.

Revision 2 (2026-12-21): new palette (ink-slate neutrals, cobalt primary, brass logo accent). Every number below is recomputed for the new colours.

## How the ratios were produced (read this)

I have no shell and no browser. Every ratio was calculated by hand from the sRGB relative-luminance formula (linearise each channel, L = 0.2126 R + 0.7152 G + 0.0722 B, ratio = (L1 + 0.05) / (L2 + 0.05)). Values are rounded to two decimals and may differ from a tool by about 0.02. Every pair has a large margin over its threshold except where noted, so rounding cannot flip a pass into a fail. **frontend-dev must add a script test that recomputes this table from `tokens.json` and fails below threshold** (handoff-checklist.md). Spot-check with any contrast checker.

Relative luminance used (L): light bg 0.9210, surface 1.0000, surface-2 0.8463, text 0.00857, text-muted 0.0812, primary 0.0871, primary-hover 0.0526, primary-subtle 0.8006, border-strong 0.1616, danger 0.1098, danger-subtle 0.8681, warning 0.0917, warning-subtle 0.8853, success 0.1111, success-subtle 0.8582, brass 0.2187. Dark bg 0.00641, surface 0.01147, surface-2 0.02107, text 0.8298, text-muted 0.4423, primary 0.3486, primary-hover 0.5012, on-primary 0.00750, primary-subtle 0.02329, border-strong 0.2811, danger 0.4667, danger-subtle 0.02310, warning 0.5757, warning-subtle 0.02891, success 0.5340, success-subtle 0.02648, brass 0.4844.

## Text and component pairs actually used

Light theme

| Foreground | Background | Use | Ratio | Needs | Result |
|---|---|---|---|---|---|
| text #121722 | bg #F5F6F8 | body text | 16.58 | 4.5 | pass |
| text #121722 | surface #FFFFFF | cards, tables, inputs | 17.93 | 4.5 | pass |
| text #121722 | surface-2 #EBEDF2 | sidebar, table header | 15.30 | 4.5 | pass |
| text-muted #475163 | bg #F5F6F8 | hints, secondary text | 7.40 | 4.5 | pass |
| text-muted #475163 | surface #FFFFFF | hints in cards, search icon | 8.00 | 4.5 | pass |
| text-muted #475163 | surface-2 #EBEDF2 | hints in sidebar/header, inactive pill | 6.83 | 4.5 | pass |
| text-muted #475163 | primary-subtle #E1E7FA | hints on selected row | 6.48 | 4.5 | pass |
| on-primary #FFFFFF | primary #2547C0 | primary button, pressed language button | 7.66 | 4.5 | pass |
| on-primary #FFFFFF | primary-hover #1B3799 | primary button hover | 10.23 | 4.5 | pass |
| primary #2547C0 | bg #F5F6F8 | links, active nav text | 7.08 | 4.5 | pass |
| primary #2547C0 | surface #FFFFFF | links in cards | 7.66 | 4.5 | pass |
| primary #2547C0 | surface-2 #EBEDF2 | links and icons in sidebar | 6.54 | 4.5 | pass |
| primary #2547C0 | primary-subtle #E1E7FA | active nav item, info badge | 6.21 | 4.5 | pass |
| text #121722 | primary-subtle #E1E7FA | selected row text | 14.52 | 4.5 | pass |
| danger #B42318 | surface #FFFFFF | error text, destructive text | 6.57 | 4.5 | pass |
| danger #B42318 | bg #F5F6F8 | error text on page | 6.08 | 4.5 | pass |
| danger #B42318 | danger-subtle #FDECEA | error banner, INSUFFICIENT_DATA badge | 5.75 | 4.5 | pass |
| on-danger #FFFFFF | danger #B42318 | destructive button | 6.57 | 4.5 | pass |
| text #121722 | danger-subtle #FDECEA | banner body text | 15.68 | 4.5 | pass |
| warning #7A4B00 | warning-subtle #FFF1CC | stale / pending / low-confidence pill, warning banner | 6.60 | 4.5 | pass |
| warning #7A4B00 | surface #FFFFFF | warning text | 7.41 | 4.5 | pass |
| warning #7A4B00 | bg #F5F6F8 | warning icon/border on page | 6.85 | 3 (UI) | pass |
| success #1E6B3A | surface #FFFFFF | success text | 6.52 | 4.5 | pass |
| success #1E6B3A | bg #F5F6F8 | success text on page | 6.03 | 4.5 | pass |
| success #1E6B3A | success-subtle #E1F3E6 | Active / Received pill, success banner | 5.64 | 4.5 | pass |
| inverse-text #F5F6F8 | inverse-bg #121722 | toast | 16.58 | 4.5 | pass |
| border-strong #687083 | surface #FFFFFF | input border | 4.96 | 3 | pass |
| border-strong #687083 | bg #F5F6F8 | checkbox, button outline | 4.59 | 3 | pass |
| border-strong #687083 | surface-2 #EBEDF2 | controls in sidebar/header | 4.24 | 3 | pass |
| focus-ring #2547C0 | bg #F5F6F8 | focus indicator | 7.08 | 3 | pass |
| focus-ring #2547C0 | surface-2 #EBEDF2 | focus indicator in sidebar | 6.54 | 3 | pass |
| brass #A8781F | surface #FFFFFF | current-nav marker, logo accent (graphic) | 3.91 | 3 | pass |
| brass #A8781F | bg #F5F6F8 | same on page | 3.61 | 3 | pass |
| brass #A8781F | surface-2 #EBEDF2 | current-nav marker on sidebar | 3.34 | 3 | pass |

Dark theme

| Foreground | Background | Use | Ratio | Needs | Result |
|---|---|---|---|---|---|
| text #E8EBF2 | bg #0F131A | body text | 15.60 | 4.5 | pass |
| text #E8EBF2 | surface #171C25 | cards, tables | 14.31 | 4.5 | pass |
| text #E8EBF2 | surface-2 #212836 | sidebar, table header | 12.38 | 4.5 | pass |
| text-muted #A9B2C3 | bg #0F131A | hints | 8.73 | 4.5 | pass |
| text-muted #A9B2C3 | surface #171C25 | hints in cards, search icon | 8.01 | 4.5 | pass |
| text-muted #A9B2C3 | surface-2 #212836 | hints in sidebar, inactive pill | 6.93 | 4.5 | pass |
| text-muted #A9B2C3 | primary-subtle #1B2850 | hints on selected row | 6.72 | 4.5 | pass |
| on-primary #0B1330 | primary #7B9BFF | primary button, pressed language button | 6.93 | 4.5 | pass |
| on-primary #0B1330 | primary-hover #A3BAFF | primary button hover | 9.59 | 4.5 | pass |
| primary #7B9BFF | bg #0F131A | links, active nav text | 7.07 | 4.5 | pass |
| primary #7B9BFF | surface #171C25 | links in cards | 6.48 | 4.5 | pass |
| primary #7B9BFF | surface-2 #212836 | links and icons in sidebar | 5.61 | 4.5 | pass |
| primary #7B9BFF | primary-subtle #1B2850 | active nav item, info badge | 5.44 | 4.5 | pass |
| text #E8EBF2 | primary-subtle #1B2850 | selected row text | 12.00 | 4.5 | pass |
| danger #FF9B8F | bg #0F131A | error text | 9.16 | 4.5 | pass |
| danger #FF9B8F | surface #171C25 | error text in cards | 8.41 | 4.5 | pass |
| danger #FF9B8F | danger-subtle #43201C | error banner, INSUFFICIENT_DATA badge | 7.07 | 4.5 | pass |
| on-danger #0B1330 | danger #FF9B8F | destructive button | 8.99 | 4.5 | pass |
| text #E8EBF2 | danger-subtle #43201C | banner body | 12.04 | 4.5 | pass |
| warning #F2C14E | bg #0F131A | warning text | 11.09 | 4.5 | pass |
| warning #F2C14E | surface #171C25 | warning text in cards | 10.18 | 4.5 | pass |
| warning #F2C14E | warning-subtle #3A2E10 | stale / pending pill, warning banner | 7.93 | 4.5 | pass |
| success #7FD39A | bg #0F131A | success text | 10.35 | 4.5 | pass |
| success #7FD39A | surface #171C25 | success text in cards | 9.50 | 4.5 | pass |
| success #7FD39A | success-subtle #17331F | Active / Received pill | 7.64 | 4.5 | pass |
| inverse-text #0F131A | inverse-bg #E8EBF2 | toast | 15.60 | 4.5 | pass |
| border-strong #8791A5 | bg #0F131A | input border | 5.87 | 3 | pass |
| border-strong #8791A5 | surface #171C25 | input border in cards | 5.39 | 3 | pass |
| border-strong #8791A5 | surface-2 #212836 | controls in sidebar | 4.66 | 3 | pass |
| focus-ring #7B9BFF | bg #0F131A | focus indicator | 7.07 | 3 | pass |
| focus-ring #7B9BFF | surface-2 #212836 | focus indicator in sidebar | 5.61 | 3 | pass |
| brass #E0B25A | surface #171C25 | current-nav marker, logo accent (graphic) | 8.69 | 3 | pass |
| brass #E0B25A | surface-2 #212836 | current-nav marker on sidebar | 7.52 | 3 | pass |

MFA screens (2026-12-21): no new colour pairs. Digit boxes, recovery codes and the setup key use `text` on `surface` and `surface-2` (already listed: 17.93 and 15.30 light, 14.31 and 12.38 dark); recovery-code tiles use `border-strong` on `surface-2` (4.24 light, 4.66 dark). The QR tile is fixed #121722 squares on #FFFFFF (17.93) in both themes for scanner contrast. Digit boxes need extra care for screen readers: group label, per-box labels, a visible submit button and a polite "Verifying…" status. Recovery codes are plain text (selectable, copyable) and the codes screen must not auto-advance or time out while the user is saving them.

Units, Job 1 (2026-12-21): no new colour pairs. The pack preview line reuses the info banner (text on primary-subtle, 14.52 light and 12.00 dark, already listed). Unit selects use `optgroup` labels, which assistive technology announces as the group name.

Status colours stay distinguishable by hue (red, amber, green, and the primary blue for info) and never by colour alone: each carries a text label, and loud-failure badges and banners also carry an icon.

Not held to a ratio, by WCAG rule: disabled controls (reduced emphasis plus an explanatory text), the decorative `border` token, the logo itself, and the design-review bar in the mockups (not part of the app).

## Icons (Material Symbols Outlined)

- Icons never carry meaning alone. Decorative glyphs are `aria-hidden`. Icon-only buttons have an `aria-label` and a `title` tooltip, both the localised action plus the record name ("Edit: Arroz selecto 5 lb"). Text buttons that also have an icon keep their visible text.
- Toggle icon buttons (show password) use a constant `aria-label` plus `aria-pressed`; only the tooltip and glyph change.
- Tooltips (`title`) are not keyboard reachable, so nothing essential lives only in a tooltip; the accessible name is the source of truth.
- If the icon font cannot load, the mockups hide glyphs and show the text label instead. The real app self-hosts the font, so this is a fallback only.
- Icon size 20px in a control at least 40px (34px compact) square; targets exceed the 24px minimum (2.5.8).

## Keyboard

- Tab order follows visual order; no positive `tabindex`. First stop on every page is the skip link.
- Focus ring: 3px solid `focus-ring`, 2px offset, on every focusable element in both themes. Never `outline: none` without a replacement.
- Menus (account menu): Enter/Space/Down opens, arrows move, Esc closes and returns focus to the trigger, Tab closes.
- Dialogs: focus moves in on open (first field, or Cancel for destructive confirmations), Tab is trapped, Esc closes unless the dialog is session-expired, focus returns to the opener.
- Tables: sortable headers are buttons inside `th` with `aria-sort`. Row actions are buttons, not click-on-row only.
- Tabs: arrows, Home, End. Stepper (import): not clickable out of order.

## Screen readers

- One `h1` per page. Landmarks: `header`, `nav` (labelled), `main`.
- Errors: summary with `role="alert"` on submit (focus moves to it), per-field messages linked with `aria-describedby`, `aria-invalid="true"`.
- Loading: `aria-busy="true"` plus a visually hidden status. Skeletons are `aria-hidden`.
- Toasts and result banners use `role="status"`; failures use `role="alert"`. The session-expired dialog is `role="alertdialog"`.
- Import progress is a `role="progressbar"` with `aria-valuenow`; the text announces phase changes, not every percent.
- `<html lang>` follows the active language; language names in the switcher carry `lang`.

## Other

- One control height token (`--control-height`, 40px, 34px compact) for buttons, inputs, selects, date fields, icon buttons and the language switch, so rows of controls align.
- Search fields are wide (about 380px preferred, up to 560px) and placeholders are short enough not to truncate in EN or ES at tablet width and above; below that the field takes the full row. Check in both languages.
- Help is in the same place on each page (3.2.6); forms never ask for the same data twice (3.3.7); password fields allow paste (3.3.8).
- Zoom to 200% and 320px text reflow must not lose content; tables scroll inside a labelled, focusable region.
- `prefers-reduced-motion` removes transitions; nothing flashes.
