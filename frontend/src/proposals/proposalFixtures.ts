import type { ForecastDetail, ItemPlan, Proposal, ProposalDetail, ProposalLine, ProposalRun, RecentCancellation, RiskCheck } from "../api/types";

// Answers of the proposal API for the component tests and the browser test. Plain data: the browser
// test runs outside Vite.

export const BUYER = { id: 8, email: "carla.nunez@costanorte.example" };
export const APPROVER = { id: 7, email: "maria.perez@costanorte.example" };

export const PROPOSAL_RUN: ProposalRun = { id: 5, forecast_run: 71, as_of: "2026-12-27", total_items: 16, order_items: 8, no_order_items: 3, insufficient_items: 4, failed_items: 1, created_at: "2026-12-28T13:10:00Z" };

export const PROPOSAL: Proposal = {
  id: 1042,
  run: 5,
  supplier: 3,
  supplier_name: "Molinos del Cibao",
  state: "proposed",
  currency_code: "DOP",
  line_count: 2,
  total: "10195.00",
  risk_severity: "MEDIUM",
  risk_checked: true,
  high_risk_checks: 0,
  medium_risk_checks: 2,
  unchecked_risk_checks: 1,
  expires_at: "2027-01-04T13:10:00Z",
  created_at: "2026-12-28T13:10:00Z",
  state_changed_at: null,
  revision: 1,
  created_by_me: false,
};

export const DETAIL: ProposalDetail = {
  ...PROPOSAL,
  created_by: BUYER,
  editors: [],
  replaced_by_run: null,
  content_hash: "v1:abc",
  approval: null,
  cancellation: null,
  cancel_refusal: "proposal_not_approved",
  edit_refusal: "role", // as an approver reads it
  last_edit: null,
  removed_lines: [],
  placement: null,
  mark_ordered_refusal: "proposal_not_approved",
  pdf_refusal: "proposal_not_approved",
  recent_cancellations: [],
  earlier_high_risks: [],
  rejection: null,
  approve_refusal: null,
  reject_refusal: null,
};

const PLAN: ItemPlan = {
  id: 501,
  run: 5,
  item: 1,
  item_sku: "ARR-001",
  item_name: "Arroz selecto",
  source: "forecast",
  status: "ORDER",
  reason: "BELOW_REORDER_POINT",
  message: "Stock and open orders are below the reorder point.",
  formula_version: "reorder-1",
  forecast: 81,
  supplier_part: 9,
  inputs: {
    stock_unit: "bag",
    service_level: "0.95",
    review_period_days: 7,
    on_hand: "34.000",
    count_date: "2026-12-26",
    stock_date: "2026-12-27",
    on_order: "0.000",
    on_order_approved: "0.000",
    open_proposals: [],
    oldest_open_order: null,
    tier: 1,
    tier_status: "OK",
    model: "naive",
    low_confidence: true,
    supplier: 3,
    lead_time_days: 7,
    moq: "20.000",
    pack_size: "10.000",
    pack_unit: "box",
    unit_cost: "245.5000",
    horizon_weeks: 2,
    min_stock: null,
    max_stock: null,
    last_data_date: "2026-12-26",
    inconsistent_stock: null,
  },
  numbers: {
    demand_from: "2026-12-28",
    demand_to: "2027-01-10",
    missing_sales_weeks: 0,
    expected_demand: "42.500",
    reorder_point: "58.250",
    position: "34.000",
    shortage: "24.250",
    packs: 3,
    quantity: "30.000",
    above_maximum: null,
  },
};

export const RICE_LINE: ProposalLine = {
  id: 601,
  proposal: 1042,
  proposal_revision: 1,
  item: 1,
  item_sku: "ARR-001",
  item_name: "Arroz selecto",
  supplier_part: 9,
  quantity: "30.000",
  stock_unit: "bag",
  pack_size: "10.000",
  pack_unit: "box",
  unit_cost: "245.5000",
  amount: "7365.00",
  explanation: "Order 30 bags: 3 boxes of 10. The forecast needs 58.25 and 34 are in stock.",
  plan: PLAN,
};

/** Planned from the minimum and maximum that a person set, so without a forecast. */
export const OIL_LINE: ProposalLine = {
  ...RICE_LINE,
  id: 602,
  item: 2,
  item_sku: "ACE-002",
  item_name: "Aceite de soya",
  quantity: "46.000",
  stock_unit: "bottle",
  pack_size: "23.000",
  unit_cost: "61.5217",
  amount: "2830.00",
  explanation: "Order 46 bottles to come back to the maximum of 50.",
  plan: {
    ...PLAN,
    id: 502,
    item: 2,
    source: "manual_rule",
    formula_version: "min-max-1",
    forecast: null,
    inputs: { ...PLAN.inputs, tier: 0, tier_status: "INSUFFICIENT_DATA", model: null, low_confidence: null, on_hand: "8.000", min_stock: "20.000", max_stock: "50.000", lead_time_days: 5, moq: "23.000", inconsistent_stock: true },
    numbers: { demand_from: null, demand_to: null, missing_sales_weeks: null, expected_demand: null, reorder_point: null, position: "8.000", shortage: "42.000", packs: 2, quantity: "46.000", above_maximum: "4.000" },
  },
};

const APPROVED_AT = "2026-12-28T14:02:00Z";

/** Approved by a person: a buyer or an administrator can cancel it. */
export const APPROVED: ProposalDetail = {
  ...DETAIL,
  state: "approved",
  state_changed_at: APPROVED_AT,
  approve_refusal: "proposal_not_waiting",
  reject_refusal: "proposal_not_waiting",
  cancel_refusal: null,
  approval: { id: 1, approved_by: APPROVER, approved_at: APPROVED_AT, reason: "Needed", justification: "", revision: 1, risk_severity: null, content_hash: "v1:abc", voided_at: null, voided_by: null },
};

/** The same order as a buyer sees it, who can print it and mark it as ordered. */
export const TO_PLACE: ProposalDetail = { ...APPROVED, mark_ordered_refusal: null, pdf_refusal: null };

/** The same order, after a buyer placed it with the supplier. */
export const placedAs = (reference: string, at = "2026-12-28T15:00:00Z"): ProposalDetail => ({
  ...TO_PLACE,
  state: "ordered",
  state_changed_at: at,
  mark_ordered_refusal: "proposal_already_ordered",
  placement: { order_reference: reference, placed_by: BUYER, placed_at: at },
});

/** The same order, after a buyer cancelled it. */
export function cancelledFrom(from: "approved" | "ordered", reason: string, at = "2026-12-28T15:00:00Z"): ProposalDetail {
  const approval = APPROVED.approval && { ...APPROVED.approval, voided_at: at, voided_by: BUYER };
  return { ...APPROVED, state: "cancelled", state_changed_at: at, cancel_refusal: "proposal_not_approved", approval, cancellation: { cancelled_by: BUYER, cancelled_at: at, cancelled_from: from, reason, content_hash: "v1:abc" } };
}

/** The oil of the proposal was in an order that had been placed. */
export const CANCELLED_BEFORE: RecentCancellation = { item: 2, proposal: 1035, quantity: "23.000", stock_unit: "box", cancelled_from: "ordered", cancelled_at: "2026-12-22T13:40:00Z", reason: "Late <b>again</b>" };

type Numbers = RiskCheck["numbers"];
const NO_NUMBERS = {} as Numbers; // the screens show the message, never these

const check = (id: number, kind: RiskCheck["kind"], line: ProposalLine | null, change: Partial<RiskCheck> = {}): RiskCheck => ({
  id,
  proposal: 1042,
  revision: 1,
  line: line?.id ?? null,
  item_sku: line?.item_sku ?? null,
  item_name: line?.item_name ?? null,
  kind,
  status: "PASSED",
  severity: null,
  reason: "PRICE_IN_RANGE",
  message: "Nothing to say.",
  rules_version: "risk-2",
  numbers: NO_NUMBERS,
  created_at: "2026-12-28T13:10:00Z",
  ...change,
});

/** One warning about the oil, and one check of it that could not be made. */
export const CHECKS: RiskCheck[] = [
  check(701, "UNIT_PRICE", RICE_LINE),
  check(702, "QUANTITY", RICE_LINE),
  check(703, "DUPLICATE", RICE_LINE),
  check(704, "UNIT_PRICE", OIL_LINE, { status: "FLAGGED", severity: "MEDIUM", reason: "PRICE_ABOVE_HISTORY", message: "The unit cost of 61.52 is 15% above the typical 53.5." }),
  check(705, "QUANTITY", OIL_LINE, { status: "INSUFFICIENT_DATA", severity: "MEDIUM", reason: "NO_FORECAST", message: "The quantity of 46 could not be checked: this item has no forecast." }),
  check(706, "DUPLICATE", OIL_LINE),
  check(707, "NEW_SUPPLIER", null),
  check(708, "SPLIT_ORDER", null),
  check(709, "BUDGET_CAP", null),
];

export const OVER_BUDGET: Partial<RiskCheck> = { status: "FLAGGED", severity: "HIGH", reason: "BUDGET_EXCEEDED", message: "This order exceeds the monthly budget (18,000 of 15,000)." };

export const LINE_FORECAST: ForecastDetail = {
  id: 81,
  run: 71,
  item: 1,
  item_sku: "ARR-001",
  item_name: "Arroz selecto",
  item_stock_unit: "bag",
  location: 1,
  status: "OK",
  message: "",
  data_cutoff: "2026-12-27",
  last_data_date: "2026-12-26",
  created_at: "2026-12-28T12:00:30Z",
  tier: 1,
  tier_status: "OK",
  tier_reasons: ["MEETS_BASELINE"],
  tier_needs: [],
  demoted_from: null,
  low_confidence: true,
  model_name: "naive",
  model_choice: "BEST_BACKTEST",
  model_error: "3.200000",
  baseline_error: "3.200000",
  covariates: [],
  horizon_weeks: 2,
  low_level: 0.1,
  high_level: 0.9,
  periods: [
    { week_start: "2026-12-28", low: "15.000", median: "21.250", high: "28.000" },
    { week_start: "2027-01-04", low: "14.000", median: "21.250", high: "29.000" },
  ],
  history: [
    { week_start: "2026-12-14", sold: "19.000", state: "observed" },
    { week_start: "2026-12-21", sold: "21.250", state: "observed" },
  ],
};

export const UNPLANNED: ItemPlan[] = [
  { ...PLAN, id: 503, item: 4, item_sku: "HAR-010", item_name: "Harina de trigo", status: "INSUFFICIENT_DATA", reason: "NO_FORECAST", message: "There is no forecast for this item.", numbers: null },
  { ...PLAN, id: 504, item: 5, item_sku: "SAL-001", item_name: "Sal fina", status: "NO_ORDER", reason: "ENOUGH_STOCK", message: "Stock and open orders cover the demand." },
];

const EDITED_AT = "2026-12-28T15:20:00Z";
/** A buyer ordered more rice, and took the oil out. */
export const EDITED: ProposalDetail = {
  ...DETAIL,
  revision: 2,
  content_hash: "v1:def",
  line_count: 1,
  total: "9820.00",
  risk_severity: null,
  medium_risk_checks: 0,
  unchecked_risk_checks: 0,
  editors: [BUYER],
  last_edit: { edited_by: BUYER, edited_at: EDITED_AT },
  removed_lines: [{ id: OIL_LINE.id, item: OIL_LINE.item, item_sku: OIL_LINE.item_sku, item_name: OIL_LINE.item_name, stock_unit: OIL_LINE.stock_unit, proposed_quantity: "46.000", removed_at: EDITED_AT }],
};
export const EDITED_RICE: ProposalLine = { ...RICE_LINE, proposal_revision: 2, quantity: "40.000", amount: "9820.00" };
