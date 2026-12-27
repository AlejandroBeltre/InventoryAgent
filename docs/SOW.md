# SOW - Inventory Decision Engine MVP

Dec 9, 2026 · Alejandro Aquiles Beltre Pimentel

> Converted from `docs/SOW.pdf` (14 pages). The two figures in the PDF (architecture and delivery plan) are images and are described in text where they appear.

## Overview and objectives

The MVP is a multi-tenant web application that forecasts demand, proposes purchase orders, and lets a human approver release each one; the system never places an order itself. "Inventory Decision Engine" is a working name.

It is built in Python (Django backend, React frontend). One forecasting and decision engine combines open-source packages (StatsForecast, Chronos-2) behind a single interface, preconfigured so a client gets useful output without tuning. First target clients are retail and e-commerce, food and perishables, and wholesale and distribution businesses.

### Objectives

- Turn sales, purchase and stock history into reorder proposals, each with the numbers and reasoning behind it.
- Make errors and fraud visible: every proposal passes explicit risk checks and a recorded, separate approval before it becomes an approved PO.
- Work out of the box on default settings, then calibrate per client as their history allows (see Calibration tiers).
- Keep the core independent of any ERP, so connectors (SAP S/4HANA first) can be added without changing it.

### Design principles

- **Human approval is structural.** The engine can only create proposals. Approval is a separate action by a different person, bound to the exact proposal contents.
- **Deterministic decisions.** Order quantities come from forecast quantiles, lead times and configured policy, not from an LLM.
- **Loud failure.** Missing or thin data produces an explicit status, never a silent guess or fallback.

## Decisions from discovery

Twelve decisions shape the scope; three were narrowed to fit one developer and about three months, and need your confirmation.

| Topic | Decision | Status |
|---|---|---|
| Deployment | Multi-tenant SaaS, one hosted instance for many clients | Confirmed |
| After approval | Stop at an approved PO record; a human places the order with the supplier | Confirmed |
| Target industries | Retail/e-commerce, food/perishables, wholesale/distribution | Confirmed |
| Languages | Spanish and English from day one | Confirmed |
| Approval rules | Single approver role, plus stricter approval for risky POs | Confirmed |
| Team and timeline | One developer, about 3 months to first usable release | Confirmed |
| Scope approach | Phased: core in the MVP, connectors and advanced inventory later | Confirmed |
| First connector | SAP S/4HANA, built in phase 2 | Confirmed |
| Data intake | Chosen: manual entry, CSV/Excel, POS/e-commerce sync, ERP sync. MVP: manual entry and CSV/Excel only | Narrowed |
| Inventory complexity | Chosen: multiple locations, lots and expiry, units and pack sizes, multi-currency. MVP: units and pack sizes, plus a location field in the data model; lots/expiry and multi-currency in phase 2 | Narrowed |
| Market data | Chosen: company history, holidays and calendar, exchange rates, web/search trends. MVP: first three; web trends in phase 2 after a source is evaluated | Narrowed |
| Security | Email/password with roles, Google/Microsoft SSO, required MFA, full audit log export, all in the MVP | Confirmed |

## Scope

The MVP covers the full loop from data entry to an approved PO for one hosted, multi-tenant product; everything that connects to outside systems waits for phase 2.

### In scope for the MVP

- Multi-tenant accounts, roles, SSO, MFA and audit log.
- Manual entry and CSV/Excel import of items, suppliers, supplier parts, sales, purchases and stock.
- Forecasting engine with per-SKU calibration tiers and data-sufficiency checks.
- Deterministic reorder policy, risk checks and the proposal and approval workflow.
- React web interface in Spanish and English.
- A connector interface and canonical data schema, with no connectors built yet.

### Out of scope for the MVP

- ERP, POS and e-commerce connectors, including SAP S/4HANA (phase 2).
- Lot and expiry handling, multi-currency purchasing, full multi-location planning, web/search-trend signals, and fine-tuning of forecasting models (phase 2).
- Sending orders to suppliers by email, EDI or API. The MVP ends at an approved PO record.
- LLM-generated explanations or decisions.
- Subscription billing, mobile apps, and supplier-facing portals.

## Functional requirements

The MVP has 38 requirements in eight groups, all required for the first release unless marked Should.

### A. Tenancy, accounts and security

- **FR-A1** Each tenant's data is isolated. Every query is tenant-scoped, and automated tests try to read across tenants and must fail.
- **FR-A2** Roles per tenant: admin, buyer, approver, viewer.
- **FR-A3** Email/password login and Google/Microsoft SSO.
- **FR-A4** MFA is required for approvers; an admin can require it for all users.
- **FR-A5** An append-only audit log records proposals, approvals, data changes and settings changes, exportable per tenant as CSV.

### B. Data entry and import

- **FR-B1** Create and edit items with unit of measure and pack size, and supplier parts with supplier, minimum order quantity, pack size, lead time and unit cost.
- **FR-B2** Record sales, purchases (ordered and received dates), stock levels and stock adjustments by hand.
- **FR-B3** CSV/Excel import with a template per entity, a preview, and a row-level error report. Invalid rows are rejected with a reason, never silently corrected.
- **FR-B4** Stockout periods are recorded or derived from stock history, so zero sales during a stockout are not read as zero demand.
- **FR-B5** Every record carries a location. The MVP runs with one default location per tenant.

### C. Forecasting

- **FR-C1** One forecasting interface wraps StatsForecast models (including intermittent-demand models) and Chronos-2 zero-shot, so models can be added or swapped.
- **FR-C2** Each forecast returns low, median and high quantiles per period over the planning horizon.
- **FR-C3** Once a SKU's tier allows it, the model is chosen per SKU by rolling backtest; the choice and its error are stored.
- **FR-C4** Covariates: local holidays and calendar, and exchange rates, passed to the models that accept them: Chronos-2, and StatsForecast's ARIMA-family, Theta and MFLES models. StatsForecast's intermittent-demand models take no covariates. The exchange-rate source is the European Central Bank daily reference rates.
- **FR-C5** A data-sufficiency gate assigns each SKU a calibration tier. Below the minimum the SKU is marked INSUFFICIENT_DATA and gets no proposal.
- **FR-C6** Every forecast is reproducible: it stores the model, its parameters and the data cutoff.
- **FR-C7** (Should) New or sparse SKUs can borrow strength from related items in the same category.

### D. Reorder policy

- **FR-D1** Reorder point and order quantity are computed from a forecast quantile at the SKU's service level, plus lead time, review period, minimum order quantity and pack size.
- **FR-D2** Settings at tenant and category level: service level, budget cap per period, review period.
- **FR-D3** Each proposal stores its inputs, formula version and forecast version, plus an explanation generated from those numbers by template.
- **FR-D4** Proposed lines are grouped by supplier into one draft PO per supplier.

### E. Risk checks

- **FR-E1** Every proposed PO runs these checks: unit price against price history, quantity against forecast, new supplier, possible duplicate PO, several small POs to one supplier that together pass a threshold, and budget cap exceeded.
- **FR-E2** Each flag has a severity and a stated reason. Thresholds are configurable per tenant, with defaults.
- **FR-E3** A PO with any high-severity flag is marked risky and needs the stricter approval in FR-F4.

### F. Proposals and approvals

- **FR-F1** A proposal moves through these states: proposed, approved, rejected, expired, cancelled, ordered. Only listed transitions are allowed; any other is refused with an error.
- **FR-F2** An approver approves or rejects with a reason. The person who created or edited a proposal cannot approve it.
- **FR-F3** An approval is bound to a hash of the proposal's contents. Any change after approval voids the approval.
- **FR-F4** A risky PO needs an approver with elevated permission and a written justification. *Decided: one elevated approver plus justification, not a second approver. Needs one permission level above the four base roles.*
- **FR-F5** Approving requires a fresh MFA check.
- **FR-F6** Proposals expire after a configurable period, and an expired proposal cannot be approved.
- **FR-F7** An approved PO produces a printable PDF record. A buyer then marks it ordered and enters the order reference, since the system does not contact suppliers.

### G. Interface

- **FR-G1** Screens for items, suppliers, sales, purchases and stock, plus an import wizard.
- **FR-G2** A stock overview showing each SKU's calibration tier and any INSUFFICIENT_DATA status.
- **FR-G3** A review queue where each proposal shows the forecast chart, the quantity reasoning and the risk flags, with approve and reject actions.
- **FR-G4** Screens for settings, users and the audit log, with export.
- **FR-G5** Spanish and English, chosen per user, with locale-aware numbers, dates and currency.
- **FR-G6** Approvers are notified of new proposals in the app and by email.

### H. Integration readiness

- **FR-H1** A connector interface and canonical schema: read items, stock and history; create a draft purchase requisition; one idempotency key per proposal. No connectors ship in the MVP.

## Calibration tiers

Every SKU is placed in one of five tiers by how much history it has, each tier unlocks more of the forecasting engine, and the client sees the tier on every SKU plus a count per tier.

| Tier | Eligibility per SKU (starting defaults) | What it enables | Client provides |
|---|---|---|---|
| 0 Manual | Less than 3 times the planning horizon of history, or fewer than 8 periods with sales | No forecast and no proposal. Status INSUFFICIENT_DATA. The buyer can set a manual min/max rule. | Current stock, supplier lead time, any sales history |
| 1 Baseline | At least 3 times the horizon, under 12 months | Naive and intermittent-demand models and Chronos-2 zero-shot. Proposals marked low confidence. No seasonal terms. | Sales (date, SKU, quantity, location), current stock, supplier-part lead times and minimums |
| 2 Calibrated | 12 months or more of sales and purchase history | Per-SKU backtest model selection, service-level and safety-stock calibration by category, lead times measured from received purchases, price-risk thresholds from price history, holiday and exchange-rate covariates kept only if they win a backtest | Tier 1 data, plus purchases with ordered and received dates and unit cost, plus stock history or stockout flags |
| 3 Seasonal | 24 months or more (two full yearly cycles) | Seasonal models and seasonal backtests; holiday and promotion effects estimated from history | Tier 2 data, plus a promotion calendar if the client keeps one |
| 4 Fine-tuned (phase 2) | 24 months or more across enough related series; the threshold is set by experiment | Chronos-2 fine-tuned on the client's data, used only if it beats the Tier 2 or 3 ensemble in backtest | Tier 3 data across many SKUs |

> Note: in the PDF the Tier 0 and Tier 1 rows are laid out ambiguously across a page break. The mapping above follows the text order: the "Less than 3 times the horizon" eligibility, "No forecast and no proposal" and INSUFFICIENT_DATA belong to Tier 0 (Manual), and "At least 3 times the horizon, under 12 months" belongs to Tier 1 (Baseline).

### How the tiers work

- The tier is evaluated per SKU and automatically. A SKU moves up when its data qualifies, and moves down with an explicit status if its data goes stale (no sales or stock updates for a configurable period).
- The defaults are starting points to tune by backtest on real client data. Oracle's planning documentation asks for at least twice as much history as prediction periods, prefers three times or more, and needs two complete cycles to detect seasonality (Oracle Predictive Planning). Hyndman and Athanasopoulos reject fixed minimum sample sizes as misleading, and note that short series leave too little data to test a model on (Forecasting: Principles and Practice).
- Calibration is not fine-tuning. A client who asks to "fine-tune with a year of data" gets Tier 2. Fine-tuning the model itself is Tier 4, a phase 2 experiment, and no accuracy gain is promised until it is tested.
- Tier 2 depends on stockout flags. Without stock history, zero-sales periods cannot be separated from stockouts, and the SKU stays at Tier 1.
- At onboarding the client receives a report of SKU counts per tier and the data that would move SKUs up a tier.

## Non-functional requirements

The system must fail visibly, keep tenants apart, and prove its approval rules with automated tests; hosting and performance targets below are proposals to confirm.

- **NFR-1** Loud failure. Every pipeline stage (import, forecast, policy, risk check) ends in an explicit status. Failed jobs, stale data, tier demotions and any use of a fallback model are shown in the interface and alerted; none is silent.
- **NFR-2** Tenant isolation. Automated tests attempt cross-tenant reads and writes on every endpoint and must fail.
- **NFR-3** Approval integrity. Tests cover self-approval blocked, a changed proposal voiding its approval, expired proposals, and every illegal state transition.
- **NFR-4** Audit. The audit log is append-only; the application's database role has no update or delete rights on it.
- **NFR-5** Secrets and encryption. Secrets live in a managed secret store. Data is encrypted in transit and at rest.
- **NFR-6** Compute. Chronos-2 has 120M parameters, and its authors say it can run on standard CPU hardware, but the paper reports GPU timings only. The MVP assumes CPU and measures latency per SKU batch before launch.
- **NFR-7** Licences. Only permissively licensed components ship. StatsForecast and the Chronos code are Apache-2.0 (StatsForecast, Chronos). The Chronos-2 weights licence must be checked on its model card before launch. TimesFM 3.0 weights are non-commercial and are not used. No code is copied from GPL-licensed projects. *Status 2026-12-09: Chronos-2 weights licence check (S1-11) done. The model card at huggingface.co/amazon/chronos-2 declares Apache-2.0 with no additional terms; go.*
- **NFR-8** Hosting. Railway for the MVP: separate services for the API, the worker and the web app, with managed PostgreSQL and Redis; GitHub Actions for CI/CD. No AWS and no Terraform. *(Amended from the PDF, which proposed AWS: ECS Fargate, RDS, S3, Terraform. Decision by the project owner. `SOW.pdf` still shows the original text.)* PDFs are stored on a Railway volume (about 5 GB per instance) for the MVP. Decision by the project owner. Uploaded import files wait in the PostgreSQL database (10 MB each at most) and are deleted when the import ends, or after 24 hours if nobody uses them. *(Changed by the project owner on 2026-12-27: Railway cannot share a volume between the API, which receives the file, and the worker, which reads it.)*
- **NFR-9** Operations. Structured logs, error tracking, a job-health view, daily automated database backups. Retention: backups 30 days, audit log 7 years, rejected values and previews of an import 30 days.
- **NFR-10** Performance. Targets (SKUs per tenant, forecast run time, page latency) are set after the sizing question in Open questions is answered; none is promised yet.

## Architecture and data model

One Python package runs the path from data to approval behind a tenant-scoped Django API, and only its last step can create an approved PO.

*Figure (image in the PDF): architecture, 5 pipeline steps and 4 platform services.*

Forecasting and the reorder rules only create proposals. The connector interface stays empty until phase 2.

### Core entities

| Entity | Holds |
|---|---|
| Tenant, user, role | Accounts, roles, SSO and MFA settings |
| Item, supplier, supplier part | Unit, pack size, minimum order quantity, lead time, unit cost |
| Location | One default per tenant in the MVP |
| Sale, purchase, stock record | History with dates, quantities, locations and stockout flags |
| Forecast | Model, parameters, data cutoff, low, median and high quantiles, calibration tier |
| Proposal and lines | Quantities, inputs, formula and forecast versions, explanation, risk flags, state |
| Approval | Approver, decision, reason, proposal hash, MFA time |
| Audit event | Append-only record of every change above |

## Delivery plan

The plan runs 13 weeks for one developer with four gates; the cut order for a slipping schedule is in the risk table.

*Figure (image in the PDF): delivery plan, 7 work packages, 4 gates, 13 weeks.*

The gates are: manual entry and CSV import working (week 4), forecasts and tiers on imported history (week 7), the full proposal-to-approved-PO flow (week 10), and acceptance against the criteria below (week 13). Durations are estimates, not commitments, until the open questions are answered.

## Phase 2 backlog

Phase 2 starts with the SAP S/4HANA connector, then adds the inventory complexity and data sources deferred from the MVP.

| # | Item | Notes |
|---|---|---|
| 1 | SAP S/4HANA connector | Reads items, stock and history; creates draft purchase requisitions through SAP's OData APIs. Approval stays inside SAP's own workflow: SAP states that S/4HANA Cloud Public Edition has no API for approving purchase requisitions. Needs a SAP test system; the options and their current terms are still to be confirmed. |
| 2 | POS and e-commerce sync | Sales sync from the platforms the first clients use; platform list to be chosen. |
| 3 | Lots and expiry | Expiry-aware ordering for perishables: stock by lot, shelf life limiting order quantity. |
| 4 | Multi-currency purchasing | Supplier prices in their own currency, converted with the exchange-rate source chosen for the MVP. |
| 5 | Full multi-location planning | Per-location stock, forecasts and policy, plus transfers between locations. |
| 6 | Web and search-trend signals | Evaluate sources, licensing and reliability first; adopt only if a backtest shows value. |
| 7 | Tier 4 fine-tuning experiment | Chronos-2 fine-tuned on client data; adopted only if it beats the calibrated ensemble in backtest. |
| 8 | More connectors | Odoo and others, on the same connector interface as SAP. |
| 9 | Order transmission | Optional emailing of an approved PO to the supplier. Changes the MVP rule that the system never contacts suppliers, so it needs a separate decision. |
| 10 | LLM explanation layer | Optional wording of explanations, with every number checked against source data and a fallback to the template text. |
| 11 | Subscription billing | Plans, invoicing and tenant onboarding for the SaaS offering. |

## Assumptions, risks and open questions

The biggest risk is scope against one developer and about three months, and nine open questions need answers before the build starts.

### Assumptions

- Data is bucketed weekly, and the planning horizon is lead time plus review period.
- The MVP runs one default location per tenant, with a location field already in the data model.
- "Stricter approval for risky POs" means an approver with elevated permission plus a written justification (FR-F4).
- Notifications are in-app and email only.
- Holiday calendar comes from the Python `holidays` package and exchange rates from the ECB daily reference rates.
- Tenant onboarding and billing are handled manually during the MVP.
- Hosting is Railway, as in NFR-8 (amended from AWS).

### Risks

| Risk | Mitigation |
|---|---|
| Scope exceeds one developer and 3 months (multi-tenancy, SSO, MFA, bilingual UI, forecasting, approvals) | Proposed cut order if the schedule slips: Google/Microsoft SSO, then email notifications, then Chronos-2 (ship StatsForecast only), then PDF styling. The approval and audit rules are never cut. |
| Chronos-2 weights licence or CPU latency is not acceptable | The forecaster interface is pluggable; StatsForecast alone is a complete fallback. |
| Foundation models may not beat statistical baselines on sparse inventory data; no evidence was found either way | Per-SKU backtest selection; the engine only uses a model that wins. |
| Clients have thin history, so most SKUs sit at Tier 0 or 1 at first | Onboarding tier report, manual min/max rules, guidance on which data to add. |
| Stockouts distort demand history | FR-B4 stockout flags; Tier 2 requires them. |
| Tenant isolation bug exposes another client's data | Tenant-scoped queries, cross-tenant tests on every endpoint (NFR-2), code review of every new endpoint. |
| SAP test system unavailable or costly when phase 2 starts | Confirm current trial terms before phase 2 planning; build the connector against a mock first. |

### Open questions

1. Risky-PO rule. Elevated approver plus justification, or a second approver? **Decided: elevated approver plus justification.**
2. Sizing. Typical SKUs per tenant, tenants at launch and sales volume, to set performance targets. **Planning assumption (no pilot yet): up to about 5,000 SKUs per tenant, 2 to 3 tenants at launch, weekly sales history. Revisit when a pilot is named.**
3. Data sources. Which free sources for holidays and exchange rates? **Decided: holidays from the Python `holidays` package (offline, tenant picks its country; licence to be confirmed when added); exchange rates from the European Central Bank daily reference rates.**
4. Pilot client. Who is first, and how much history do they actually have? **Decided: no pilot yet; planning defaults above.**
5. Multi-location. Does the first pilot need real per-location planning in the MVP? **Decided: no. One default location per tenant, with the location field in the data model.**
6. Local requirements. Any tax or document-format rules for PO records in the markets you sell to? **Decided: generic PO record, no country-specific tax fields in the MVP.**
7. Retention. How long are backups and the audit log kept? **Decided: backups 30 days, audit log 7 years. Nothing is purged in the MVP; the policy is documented only.** *(Exception, decided by the project owner on 2026-12-27: the rejected values and the preview of an import are removed 30 days after it ends.)*
8. Pricing. Are calibration tiers sold as separate plans?
9. Phase 2 platforms. Which POS and e-commerce systems come first?

## Acceptance criteria and success metrics

The MVP is accepted when the full loop runs end to end for two separate tenants and the approval and isolation rules pass their automated tests.

### Acceptance criteria

1. **AC-1 End-to-end flow.** Import history by CSV, see a forecast, receive a proposal, approve it as a different user after an MFA check, download the approved PO PDF, and mark it ordered.
2. **AC-2 Approval rules.** Tests show that the creator cannot approve, an edited proposal loses its approval, an expired proposal cannot be approved, and an illegal state change is refused.
3. **AC-3 Tenant isolation.** Tests with two tenants show no read or write crosses between them on any endpoint.
4. **AC-4 Import.** A file with invalid rows rejects those rows with reasons and imports the valid ones; nothing is corrected silently.
5. **AC-5 Tier gating.** A SKU with too little history shows INSUFFICIENT_DATA and produces no proposal; a SKU with enough history is placed in the right tier.
6. **AC-6 Backtest report.** For each SKU at Tier 2 or above, the stored backtest compares the chosen model's error with a naive baseline. No accuracy target is promised.
7. **AC-7 Languages.** Every screen and notification is available in Spanish and English.
8. **AC-8 Audit.** The exported audit log contains every event from the end-to-end flow above.
9. **AC-9 Documentation.** Setup guide, CSV templates, and a user guide for buyers and approvers.

### Success metrics for the pilot

Targets are set with the pilot client once their data is in; these are the measures to track.

- Share of proposals approved without edits.
- Forecast error against the naive baseline, reported per tier.
- Stockout and overstock incidents on pilot SKUs, before and after.
- Time from proposal to decision.
- Share of SKUs at each tier over time.
