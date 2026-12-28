import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { ForecastDetail, ForecastRun, Item, ItemForecast, Location, Purchase, Role, Sale, StockAdjustment, StockCount, Stockout, Supplier, SupplierPart, Unit } from "../api/types";
import type { Language } from "../i18n/language";
import { apiError, installFetch, json, userWithRole, type Handler } from "../test/fetchMock";
import { copy, renderApp, type Key } from "../test/render";
import { signedInRoutes } from "../test/setupApi";

// Records and helpers shared by the tests of the data screens.

export const RICE: Item = { id: 1, sku: "ARR-001", name: "Arroz selecto", category: null, category_name: null, stock_unit: "bag", net_content_quantity: "5.000", net_content_unit: "lb", net_content_label: "5 lb", min_stock: null, max_stock: null, is_active: true };
export const FLOUR: Item = { id: 2, sku: "HAR-010", name: "Harina de trigo", category: null, category_name: null, stock_unit: "kg", net_content_quantity: null, net_content_unit: null, net_content_label: null, min_stock: null, max_stock: null, is_active: true };
export const MILL: Supplier = { id: 3, name: "Molinos del Cibao", is_active: true };
export const PORT: Supplier = { id: 4, name: "Importadora Puerto", is_active: true };
export const PART: SupplierPart = {
  id: 9,
  supplier: 3,
  supplier_name: MILL.name,
  item: 1,
  item_sku: RICE.sku,
  item_name: RICE.name,
  item_stock_unit: "bag",
  moq: "20.000",
  pack_size: "10.000",
  pack_unit: "box",
  pack_label: "10 bags per box",
  lead_time_days: 7,
  unit_cost: "152.5000",
  is_active: true,
};
const onRice = { item: 1, item_sku: RICE.sku, item_name: RICE.name, item_stock_unit: "bag", location: 1, location_code: "MAIN" };
export const SALE: Sale = { id: 21, ...onRice, date: "2026-12-03", quantity: "0.500", unit_price: null };
export const PURCHASE: Purchase = {
  id: 31,
  ...onRice,
  supplier: 3,
  supplier_name: MILL.name,
  supplier_part: 9,
  proposal: null,
  ordered_date: "2026-11-20",
  received_date: null,
  quantity: "3.000",
  unit_cost: "0.1000",
};
export const COUNT: StockCount = { id: 41, ...onRice, as_of_date: "2026-12-01", on_hand: "1.000", source: "count", is_stockout: false };
export const ADJUSTMENT: StockAdjustment = { id: 51, ...onRice, date: "2026-12-02", delta: "-2.500", reason: "damage", note: "Bolsas rotas" };
export const STOCKOUT: Stockout = { id: 61, ...onRice, start_date: "2026-12-04", end_date: null };
const MAIN: Location = { id: 1, code: "MAIN", name: "Principal", is_default: true };

export const RUN: ForecastRun = {
  id: 71,
  status: "succeeded",
  error: null,
  data_cutoff: "2026-12-27",
  first_week: "2026-12-28",
  missing_sales: null,
  review_period_days: 7,
  holiday_country: "",
  exchange_rate_currency: "",
  exchange_rate_status: "",
  total_items: 2,
  forecast_items: 1,
  insufficient_items: 1,
  failed_items: 0,
  created_at: "2026-12-28T12:00:00Z",
  started_at: "2026-12-28T12:00:01Z",
  finished_at: "2026-12-28T12:01:00Z",
};
export const RICE_FORECAST: ItemForecast = {
  id: 81,
  status: "OK",
  tier: 2,
  tier_reasons: ["MEETS_CALIBRATED"],
  low_confidence: false,
  demoted_from: null,
  last_data_date: "2026-12-26",
  first_period: { week_start: "2026-12-28", low: "40.125", median: "61.849", high: "88.961" },
};
export const FLOUR_FORECAST: ItemForecast = { id: 82, status: "INSUFFICIENT_DATA", tier: 0, tier_reasons: ["BELOW_MINIMUM"], low_confidence: null, demoted_from: null, last_data_date: "2026-12-20", first_period: null };
export const RICE_DETAIL: ForecastDetail = {
  ...RICE_FORECAST,
  run: 71,
  item: 1,
  item_sku: RICE.sku,
  item_name: RICE.name,
  item_stock_unit: "bag",
  location: 1,
  message: "",
  data_cutoff: "2026-12-27",
  created_at: "2026-12-28T12:00:30Z",
  tier_status: "OK",
  tier_needs: [{ code: "HISTORY_WEEKS", have: 70, required: 104, message: "Add 34 more weeks of sales history." }],
  model_name: "auto_ets",
  model_choice: "BEST_BACKTEST",
  model_error: "3.200000",
  baseline_error: "4.100000",
  covariates: [],
  horizon_weeks: 2,
  low_level: 0.1,
  high_level: 0.9,
  periods: [
    { week_start: "2026-12-28", low: "40.125", median: "61.849", high: "88.961" },
    { week_start: "2027-01-04", low: "39.000", median: "1.000", high: "90.000" },
  ],
  history: [
    { week_start: "2026-12-07", sold: "55.125", state: "observed" },
    { week_start: "2026-12-14", sold: "12.000", state: "stockout" },
    { week_start: "2026-12-21", sold: "60.000", state: "unverified" },
  ],
};
export const tierReport = (tiers: [number, number, number, number], failed_items = 0, not_covered_items = 0): Response =>
  json(200, {
    run: RUN.id,
    data_cutoff: RUN.data_cutoff,
    total_items: tiers.reduce((sum, items) => sum + items, failed_items + not_covered_items),
    tiers: tiers.map((items, tier) => ({ tier, name: String(tier), items })),
    failed_items,
    not_covered_items,
    needs: [],
  });

const unit = (code: string, kind: string): Unit => ({ code, kind, name: code, name_plural: code, abbreviation: code });

export const page = (results: unknown[], count = results.length): Response => json(200, { count, next: null, previous: null, results });
export const invalid = (errors: Record<string, { message: string; code: string }[]>): Response => apiError(400, "invalid_request", "The request is invalid.", { errors });

export function api(routes: Record<string, Handler | Handler[]> = {}, role: Role = "admin"): ReturnType<typeof installFetch> {
  return installFetch({
    ...signedInRoutes(userWithRole(role)),
    "GET /api/items/": () => page([{ ...RICE, forecast: null }, { ...FLOUR, forecast: null }]),
    "GET /api/items/1/": () => json(200, RICE),
    "GET /api/suppliers/": () => page([MILL, PORT]),
    "GET /api/suppliers/3/": () => json(200, MILL),
    "GET /api/units/": () => json(200, { results: [unit("lb", "weight"), unit("kg", "weight"), unit("bag", "packaging"), unit("box", "packaging")] }),
    "GET /api/locations/": () => page([MAIN]),
    "GET /api/supplier-parts/": () => page([PART]),
    "GET /api/supplier-parts/9/": () => json(200, PART),
    "GET /api/sales/": () => page([SALE]),
    "GET /api/sales/21/": () => json(200, SALE),
    "GET /api/purchases/": () => page([PURCHASE]),
    "GET /api/purchases/31/": () => json(200, PURCHASE),
    "GET /api/stock-records/": () => page([COUNT]),
    "GET /api/stock-records/41/": () => json(200, COUNT),
    "GET /api/stock-adjustments/": () => page([ADJUSTMENT]),
    "GET /api/stock-adjustments/51/": () => json(200, ADJUSTMENT),
    "GET /api/stockout-periods/": () => page([STOCKOUT]),
    "GET /api/stockout-periods/61/": () => json(200, STOCKOUT),
    "GET /api/stock-overview/": (call) =>
      page(
        queryOf(call.path)["forecast_status"] === "STALE_DATA"
          ? []
          : [
              { id: 1, sku: RICE.sku, name: RICE.name, stock_unit: "bag", latest_on_hand: "0.000", latest_count_date: "2026-12-01", forecast: RICE_FORECAST },
              { id: 2, sku: FLOUR.sku, name: FLOUR.name, stock_unit: "kg", latest_on_hand: null, latest_count_date: null, forecast: FLOUR_FORECAST },
            ],
      ),
    "GET /api/forecast-runs/": () => page([RUN]),
    "GET /api/forecast-runs/71/tier-report/": () => tierReport([1, 0, 1, 0]),
    "GET /api/forecasts/81/": () => json(200, RICE_DETAIL),
    ...routes,
  });
}

export async function open(route: string, language: Language = "en"): Promise<ReturnType<typeof userEvent.setup>> {
  await renderApp({ route, language });
  return userEvent.setup();
}

/** A field by the start of its label (a required one adds "(required)"). Dates have no role. */
export const control = (key: Key, language: Language = "en"): HTMLElement => screen.getByLabelText(new RegExp(`^${copy(language, key).replace(/[()]/g, "\\$&")}`));
export const button = (key: Key, language: Language = "en"): HTMLElement => screen.getByRole("button", { name: copy(language, key) });
/** What a list asked for, page members left out. */
export function queryOf(path: string): Record<string, string> {
  const query = new URLSearchParams(path.split("?")[1]);
  query.delete("page");
  query.delete("page_size");
  return Object.fromEntries(query);
}
