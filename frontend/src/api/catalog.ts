// Endpoint functions for items, suppliers and units (S2-03, S2-21). Thin and typed; no state.
// Paths and query names are checked against the generated schema, so a renamed endpoint or
// parameter fails the type check instead of failing in the browser.

import { apiRequest } from "./client";
import type { paths } from "./schema";
import type {
  Item,
  ItemCreate,
  ItemPatch,
  Page,
  Supplier,
  SupplierCreate,
  SupplierPatch,
  Unit,
} from "./types";

export type QueryOf<P extends keyof paths> = paths[P] extends { get: { parameters: { query?: infer Q } } } ? NonNullable<Q> : never;

export type ItemQuery = QueryOf<"/api/items/">;
export type SupplierQuery = QueryOf<"/api/suppliers/">;
export type ItemOrdering = NonNullable<ItemQuery["ordering"]>[number];
export type SupplierOrdering = NonNullable<SupplierQuery["ordering"]>[number];

const ITEMS = "/api/items/" satisfies keyof paths;
const SUPPLIERS = "/api/suppliers/" satisfies keyof paths;
const UNITS = "/api/units/" satisfies keyof paths;

export function withQuery(path: string, query: Record<string, string | number | boolean | readonly string[] | undefined>): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined) {
      params.set(name, Array.isArray(value) ? value.join(",") : String(value));
    }
  }
  const text = params.toString();
  return text === "" ? path : `${path}?${text}`;
}

export function listItems(query: ItemQuery, signal?: AbortSignal): Promise<Page<Item>> {
  return apiRequest(withQuery(ITEMS, query), { signal });
}

export function getItem(id: number, signal?: AbortSignal): Promise<Item> {
  return apiRequest(`${ITEMS}${id}/`, { signal });
}

export function createItem(body: ItemCreate): Promise<Item> {
  return apiRequest(ITEMS, { method: "POST", body });
}

/** PATCH: only the fields given are written, so a colleague's change to another field survives. */
export function updateItem(id: number, body: ItemPatch): Promise<Item> {
  return apiRequest(`${ITEMS}${id}/`, { method: "PATCH", body });
}

export function listSuppliers(query: SupplierQuery, signal?: AbortSignal): Promise<Page<Supplier>> {
  return apiRequest(withQuery(SUPPLIERS, query), { signal });
}

export function getSupplier(id: number, signal?: AbortSignal): Promise<Supplier> {
  return apiRequest(`${SUPPLIERS}${id}/`, { signal });
}

export function createSupplier(body: SupplierCreate): Promise<Supplier> {
  return apiRequest(SUPPLIERS, { method: "POST", body });
}

export function updateSupplier(id: number, body: SupplierPatch): Promise<Supplier> {
  return apiRequest(`${SUPPLIERS}${id}/`, { method: "PATCH", body });
}

export async function listUnits(signal?: AbortSignal): Promise<Unit[]> {
  const body = await apiRequest<{ results: Unit[] }>(UNITS, { signal });
  return body.results;
}
