# Accessibility

Target: WCAG 2.2 level AA. Thresholds: normal text 4.5:1; large text (18.66px bold or 24px regular and up) and UI component boundaries or state indicators 3:1.

## How the ratios were produced (read this)

I have no shell and no browser. Every ratio below was calculated by hand from the sRGB relative-luminance formula (linearise each channel, L = 0.2126 R + 0.7152 G + 0.0722 B, ratio = (L1 + 0.05) / (L2 + 0.05)). Values are rounded to two decimals and may be off by about 0.02 from a tool. Every pair has a large margin over its threshold except where noted, so a rounding error cannot flip a pass into a fail. **frontend-dev must add a script test that recomputes this table from `tokens.json` and fails below threshold** (see handoff-checklist.md). The owner should also spot-check with any contrast checker.

## Text and component pairs actually used

Light theme

| Foreground | Background | Use | Ratio | Needs | Result |
|---|---|---|---|---|---|
| text #1D1B16 | bg #FAF8F4 | body text | 16.22 | 4.5 | pass |
| text #1D1B16 | surface #FFFFFF | cards, tables, inputs | 17.20 | 4.5 | pass |
| text #1D1B16 | surface-2 #F2EFE8 | sidebar, table header | 14.98 | 4.5 | pass |
| text-muted #5B574D | bg #FAF8F4 | hints, secondary text | 6.79 | 4.5 | pass |
| text-muted #5B574D | surface #FFFFFF | hints in cards | 7.21 | 4.5 | pass |
| text-muted #5B574D | surface-2 #F2EFE8 | hints in sidebar/header | 6.27 | 4.5 | pass |
| text-muted #5B574D | primary-subtle #DCEEEF | hints on selected row | 6.01 | 4.5 | pass |
| on-primary #FFFFFF | primary #0F5C63 | primary button | 7.69 | 4.5 | pass |
| on-primary #FFFFFF | primary-hover #0B4A50 | primary button hover | 9.96 | 4.5 | pass |
| primary #0F5C63 | bg #FAF8F4 | links, active nav text | 7.25 | 4.5 | pass |
| primary #0F5C63 | surface #FFFFFF | links in cards | 7.69 | 4.5 | pass |
| primary #0F5C63 | primary-subtle #DCEEEF | active nav item, info badge | 6.42 | 4.5 | pass |
| text #1D1B16 | primary-subtle #DCEEEF | selected row text | 14.35 | 4.5 | pass |
| danger #A3261D | surface #FFFFFF | error text, destructive text | 7.36 | 4.5 | pass |
| danger #A3261D | bg #FAF8F4 | error text on page | 6.94 | 4.5 | pass |
| danger #A3261D | danger-subtle #FBE9E6 | error banner, INSUFFICIENT_DATA badge | 6.27 | 4.5 | pass |
| on-danger #FFFFFF | danger #A3261D | destructive button | 7.36 | 4.5 | pass |
| text #1D1B16 | danger-subtle #FBE9E6 | banner body text | 14.66 | 4.5 | pass |
| warning #7A4B00 | warning-subtle #FFF1CC | stale / low-confidence badge, warning banner | 6.60 | 4.5 | pass |
| warning #7A4B00 | surface #FFFFFF | warning text | 7.41 | 4.5 | pass |
| warning #7A4B00 | bg #FAF8F4 | warning icon/border on page | 6.99 | 3 (UI) | pass |
| success #1E6B3A | surface #FFFFFF | success text | 6.52 | 4.5 | pass |
| success #1E6B3A | bg #FAF8F4 | success text on page | 6.14 | 4.5 | pass |
| success #1E6B3A | success-subtle #E1F3E6 | success badge | 5.64 | 4.5 | pass |
| inverse-text #FAF8F4 | inverse-bg #1D1B16 | toast | 16.22 | 4.5 | pass |
| border-strong #7A7468 | surface #FFFFFF | input border | 4.64 | 3 | pass |
| border-strong #7A7468 | bg #FAF8F4 | checkbox, button outline | 4.37 | 3 | pass |
| border-strong #7A7468 | surface-2 #F2EFE8 | controls in sidebar/header | 4.04 | 3 | pass |
| focus-ring #0F5C63 | bg #FAF8F4 | focus indicator | 7.25 | 3 | pass |
| focus-ring #0F5C63 | surface-2 #F2EFE8 | focus indicator in sidebar | 6.70 | 3 | pass |

Dark theme

| Foreground | Background | Use | Ratio | Needs | Result |
|---|---|---|---|---|---|
| text #ECE9DF | bg #151613 | body text | 14.95 | 4.5 | pass |
| text #ECE9DF | surface #1E1F1B | cards, tables | 13.64 | 4.5 | pass |
| text #ECE9DF | surface-2 #292A25 | sidebar, table header | 11.90 | 4.5 | pass |
| text-muted #B5B1A3 | bg #151613 | hints | 8.47 | 4.5 | pass |
| text-muted #B5B1A3 | surface #1E1F1B | hints in cards | 7.72 | 4.5 | pass |
| text-muted #B5B1A3 | surface-2 #292A25 | hints in sidebar | 6.74 | 4.5 | pass |
| text-muted #B5B1A3 | primary-subtle #12373B | hints on selected row | 5.99 | 4.5 | pass |
| on-primary #0A1F22 | primary #5FC3CC | primary button | 8.25 | 4.5 | pass |
| on-primary #0A1F22 | primary-hover #86D3DA | primary button hover | 10.01 | 4.5 | pass |
| primary #5FC3CC | bg #151613 | links, active nav text | 8.79 | 4.5 | pass |
| primary #5FC3CC | surface #1E1F1B | links in cards | 8.02 | 4.5 | pass |
| primary #5FC3CC | surface-2 #292A25 | links in sidebar | 6.99 | 4.5 | pass |
| primary #5FC3CC | primary-subtle #12373B | active nav item, info badge | 6.22 | 4.5 | pass |
| text #ECE9DF | primary-subtle #12373B | selected row text | 10.57 | 4.5 | pass |
| danger #FF9B8F | bg #151613 | error text | 8.94 | 4.5 | pass |
| danger #FF9B8F | surface #1E1F1B | error text in cards | 8.16 | 4.5 | pass |
| danger #FF9B8F | danger-subtle #43201C | error banner, INSUFFICIENT_DATA badge | 7.07 | 4.5 | pass |
| on-danger #0A1F22 | danger #FF9B8F | destructive button | 8.39 | 4.5 | pass |
| text #ECE9DF | danger-subtle #43201C | banner body | 11.82 | 4.5 | pass |
| warning #F2C14E | bg #151613 | warning text | 10.82 | 4.5 | pass |
| warning #F2C14E | surface #1E1F1B | warning text in cards | 9.87 | 4.5 | pass |
| warning #F2C14E | warning-subtle #3A2E10 | stale badge, warning banner | 7.93 | 4.5 | pass |
| success #7FD39A | bg #151613 | success text | 10.10 | 4.5 | pass |
| success #7FD39A | surface #1E1F1B | success text in cards | 9.22 | 4.5 | pass |
| success #7FD39A | success-subtle #17331F | success badge | 7.64 | 4.5 | pass |
| inverse-text #151613 | inverse-bg #ECE9DF | toast | 14.95 | 4.5 | pass |
| border-strong #8A8677 | bg #151613 | input border | 4.98 | 3 | pass |
| border-strong #8A8677 | surface #1E1F1B | input border in cards | 4.54 | 3 | pass |
| border-strong #8A8677 | surface-2 #292A25 | controls in sidebar | 3.96 | 3 | pass |
| focus-ring #5FC3CC | bg #151613 | focus indicator | 8.79 | 3 | pass |
| focus-ring #5FC3CC | surface-2 #292A25 | focus indicator in sidebar | 6.99 | 3 | pass |

Not held to a ratio, by WCAG rule: disabled controls (they use `text-muted` at reduced emphasis plus an explanatory text, never colour alone), the decorative `border` token (dividers; every control that needs a boundary uses `border-strong`), and the design-review bar in the mockups (not part of the app).

Colour is never the only cue: every status badge carries a text label and an icon glyph; every error carries text, an icon and `aria-invalid`.

## Keyboard

- Tab order follows visual order; no positive `tabindex`. First stop on every page is the skip link.
- Focus ring: 3px solid `focus-ring`, 2px offset, on every focusable element in both themes. Never `outline: none` without a replacement.
- Menus (user menu, row actions): Enter/Space/ArrowDown opens, arrows move, Esc closes and returns focus to the trigger, Tab closes.
- Dialogs: focus moves in on open (to the first field, or to Cancel for destructive confirmations), Tab is trapped, Esc closes unless the dialog is the session-expired dialog, focus returns to the opener.
- Tables: sortable headers are buttons inside `th` with `aria-sort`. Row actions are buttons, not click-on-row only.
- Stepper (import): not clickable out of order; Back and Next buttons are the controls.

## Screen readers

- One `h1` per page. Landmarks: `header`, `nav` (labelled), `main`, no unlabeled duplicates.
- Errors: a summary with `role="alert"` on submit (focus moves to it), plus per-field messages linked with `aria-describedby`, and `aria-invalid="true"`. Field errors never rely on placeholder text.
- Loading: `aria-busy="true"` on the region plus a visually hidden "Loading…" status. Skeletons are `aria-hidden`.
- Toasts and banners that report results use `role="status"` (polite); failures use `role="alert"`. The session-expired dialog is `role="alertdialog"`.
- Live import progress is a `role="progressbar"` with `aria-valuenow`, and updates are throttled so the live region is announced at most every 5 seconds.
- Language: `<html lang>` follows the active language. Mixed-language strings (language names in the switcher) carry `lang`.

## Other

- Targets: controls are 40px high (34px in compact density), above the 24px WCAG 2.2 floor (2.5.8). Dragging is never required: the file drop zone also has a button (2.5.7).
- Help is in the same place on each page (3.2.6) and forms do not ask for the same data twice (3.3.7). Login does not block paste into password fields (3.3.8); show/hide password is provided.
- Zoom to 200% and a 320px-wide text reflow must not lose content; tables scroll inside a labelled, focusable region on narrow windows.
- `prefers-reduced-motion` removes transitions; nothing flashes.
- Dark and light follow the OS by default; the choice is stored per user (see open-questions.md).
