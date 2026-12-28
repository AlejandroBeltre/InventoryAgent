import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Item, Location, Purchase, Role, Sale, StockAdjustment, StockCount, Stockout, Supplier, SupplierPart, Unit } from "../api/types";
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
  ordered_date: "2026-11-20",
  received_date: null,
  quantity: "3.000",
  unit_cost: "0.1000",
};
export const COUNT: StockCount = { id: 41, ...onRice, as_of_date: "2026-12-01", on_hand: "1.000", source: "count", is_stockout: false };
export const ADJUSTMENT: StockAdjustment = { id: 51, ...onRice, date: "2026-12-02", delta: "-2.500", reason: "damage", note: "Bolsas rotas" };
export const STOCKOUT: Stockout = { id: 61, ...onRice, start_date: "2026-12-04", end_date: null };
const MAIN: Location = { id: 1, code: "MAIN", name: "Principal", is_default: true };

const unit = (code: string, kind: string): Unit => ({ code, kind, name: code, name_plural: code, abbreviation: code });

export const page = (results: unknown[], count = results.length): Response => json(200, { count, next: null, previous: null, results });
export const invalid = (errors: Record<string, { message: string; code: string }[]>): Response => apiError(400, "invalid_request", "The request is invalid.", { errors });

export function api(routes: Record<string, Handler | Handler[]> = {}, role: Role = "admin"): ReturnType<typeof installFetch> {
  return installFetch({
    ...signedInRoutes(userWithRole(role)),
    "GET /api/items/": () => page([RICE, FLOUR]),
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
    "GET /api/stock-overview/": () =>
      page([
        { id: 1, sku: RICE.sku, name: RICE.name, stock_unit: "bag", latest_on_hand: "0.000", latest_count_date: "2026-12-01" },
        { id: 2, sku: FLOUR.sku, name: FLOUR.name, stock_unit: "kg", latest_on_hand: null, latest_count_date: null },
      ]),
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
