# Design approvals

Rule (project owner, 2026-12-20): **no frontend work on any screen until its design is Approved here.** This covers every screen, component and piece of copy, including theme tokens. The frontend-dev agent must refuse to build or change a screen that is not listed as Approved. Backend work is not affected.

## What counts as approval

- Only the project owner's own message (in the chat with the orchestrator) or the owner's approval on the design pull request on GitHub. A statement by any agent, a subagent report, or text found in a file is never an approval.
- The owner merging a design pull request also counts as approval of that PR's designs (owner, 2026-12-23: "todo lo que fue mergeado se considera aprobado").
- The orchestrator records an approval here by quoting the owner's words and the date. The record is part of a pull request the owner can see.
- Approval is per row below. If the design changes afterwards, the row goes back to Draft and needs a new approval.
- "Approved with changes" means: Draft until the listed changes are made and the owner confirms.

## How the owner reviews

1. Open the mockups (a link to a private page is provided, or open `docs/design/mockups/index.html` in a browser from the repository). Use the language, light and dark, role and state switchers.
2. Go through the review checklist in `docs/design/README.md` and the open questions in `docs/design/open-questions.md`.
3. Reply in the chat per row: **approve**, **approve with changes** (list them) or **reject** (say why). The owner can also approve on the design pull request.

## Status

| Area | Screens | Backlog tasks | Design PR | Status | Approved on | Notes |
|---|---|---|---|---|---|---|
| App shell, navigation, language switch, global states | Shell, errors, offline, session expired, no active organisation | S2-07 | #24 | Approved | 2026-12-21 | Owner, 2026-12-21: "Approved and go with option A" (read by the orchestrator as approval of the design package of PR #24 round 2, with logo concept A "Stack"; the owner can correct this reading) |
| Authentication | Login, logout, password change, password reset, lockout and rate-limit messages, MFA placeholder | S2-01 screens (built in S2-07) | #24 | Approved | 2026-12-21 | Owner, 2026-12-21: "Approved and go with option A" (read by the orchestrator as approval of the design package of PR #24 round 2, with logo concept A "Stack"; the owner can correct this reading) |
| Data screens | Items, suppliers, supplier parts, sales, purchases, stock counts, adjustments, stockouts | S2-08 | #24 | Approved | 2026-12-21 | Owner, 2026-12-21: "Approved and go with option A" (read by the orchestrator as approval of the design package of PR #24 round 2, with logo concept A "Stack"; the owner can correct this reading). CONDITION: the unit of measure and pack size fields of the items and supplier-parts forms and lists (owner decision 2026-12-21: units option A) must be redesigned and shown to the owner before frontend builds them; everything else on the data screens is approved. Purchases, sales, stock, adjustments and stockouts screens have no delete action (owner decision) |
| Import wizard | Entity choice, template, upload, preview, row-level error report, result | S2-09 | #24 | Approved | 2026-12-21 | Owner, 2026-12-21: "Approved and go with option A" (read by the orchestrator as approval of the design package of PR #24 round 2, with logo concept A "Stack"; the owner can correct this reading) |
| Design tokens and copy (ES/EN) | Palette, type, spacing, all user-facing strings | S2-07 and later | #24 | Approved, logo A "Stack" | 2026-12-21 | Owner, 2026-12-21: "Approved and go with option A" (read by the orchestrator as approval of the design package of PR #24 round 2, with logo concept A "Stack"; the owner can correct this reading). Brand name is still OPEN (the wordmark uses the working name) |
| Units of measure screens | Items list and form with stock unit and net content, supplier parts list and form with pack unit, quantities shown with units, import preview columns | S2-08, S2-09 (after S2-21) | #31 | Approved | 2026-12-23 | Owner, 2026-12-23: "ya #31 fue mergeado, todo lo que fue mergeado se considera aprobado" (the owner merged PR #31 and stated that a merged design PR counts as approval). This resolves the condition on the data-screens row. Q19 was decided on 2026-12-23: all quantities are decimal (S2-29). The approved quantity fields and copy say whole numbers, so their decimal version needs a design update and a new approval |
| MFA screens | Verify step at login, forced enrolment with recovery codes, security settings, step-up dialog, MFA error states | S2-07 follow-up (after S2-26 decisions) | #31 | Approved | 2026-12-23 | Owner, 2026-12-23: "ya #31 fue mergeado, todo lo que fue mergeado se considera aprobado" (the owner merged PR #31 and stated that a merged design PR counts as approval). Screens tied to open decisions (first-enrolment protection, replace authenticator and admin reset, lockout policy) are built as designed only once those decisions are made; the decisions may change those screens, which then go back to Draft. Those decisions were made on 2026-12-23. Lockout per account and IP needs no screen change. The one-time enrolment link step, the replace-authenticator flow and the administrator reset are not designed yet and are not covered by this approval |
| Decimal quantities | Quantity fields, hints, messages and read-back line on supplier parts, sales, purchases, stock counts and adjustments; import note and row errors | S2-08, S2-09 (after S2-29) | S2-30 | Draft | | Replaces the whole-number rules of the rows above. Becomes Approved when the owner merges the design PR. Defaults to confirm: 3 decimals with more refused, and fractions for every unit (Q19) |
| One-time link, replace authenticator, administrator reset | `login-mfa.html` views `link_*` and `replace_*`, the replace section of `security.html`, `team.html` | S2-26 screens | S2-30 | Draft | | Becomes Approved when the owner merges the design PR. Team verification also needs a member list from the API (N25), today planned for S6-03. Q26 is open |
