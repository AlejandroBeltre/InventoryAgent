// Endpoint functions for sales, purchases and stock (S2-04). Thin and typed; no state.

import { apiRequest } from "./client";
import { resource, withQuery, type QueryOf } from "./query";
import type { paths } from "./schema";
import type {
  Page,
  Purchase,
  PurchaseCreate,
  PurchasePatch,
  Sale,
  SaleCreate,
  SalePatch,
  StockAdjustment,
  StockAdjustmentCreate,
  StockAdjustmentPatch,
  StockCount,
  StockCountCreate,
  StockCountPatch,
  StockOverviewRow,
  Stockout,
  StockoutCreate,
  StockoutPatch,
} from "./types";

export type SaleQuery = QueryOf<"/api/sales/">;
export type PurchaseQuery = QueryOf<"/api/purchases/">;
export type CountQuery = QueryOf<"/api/stock-records/">;
export type AdjustmentQuery = QueryOf<"/api/stock-adjustments/">;
export type StockoutQuery = QueryOf<"/api/stockout-periods/">;
export type OverviewQuery = QueryOf<"/api/stock-overview/">;
export type OrderingOf<Query extends { ordering?: readonly unknown[] }> = NonNullable<Query["ordering"]>[number];

const SALES = "/api/sales/" satisfies keyof paths;
const PURCHASES = "/api/purchases/" satisfies keyof paths;
const COUNTS = "/api/stock-records/" satisfies keyof paths;
const ADJUSTMENTS = "/api/stock-adjustments/" satisfies keyof paths;
const STOCKOUTS = "/api/stockout-periods/" satisfies keyof paths;
const OVERVIEW = "/api/stock-overview/" satisfies keyof paths;

export const sales = resource<Sale, SaleQuery, SaleCreate, SalePatch>(SALES);
export const purchases = resource<Purchase, PurchaseQuery, PurchaseCreate, PurchasePatch>(PURCHASES);
export const stockCounts = resource<StockCount, CountQuery, StockCountCreate, StockCountPatch>(COUNTS);
export const stockAdjustments = resource<StockAdjustment, AdjustmentQuery, StockAdjustmentCreate, StockAdjustmentPatch>(ADJUSTMENTS);
export const stockouts = resource<Stockout, StockoutQuery, StockoutCreate, StockoutPatch>(STOCKOUTS);

export function listStockOverview(query: OverviewQuery, signal?: AbortSignal): Promise<Page<StockOverviewRow>> {
  return apiRequest(withQuery(OVERVIEW, query), { signal });
}
