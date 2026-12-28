// Endpoint functions for items, suppliers, supplier parts, locations and units (S2-03, S2-21). Thin and typed; no state.
// Paths and query names are checked against the generated schema, so a renamed endpoint or
// parameter fails the type check instead of failing in the browser.

import { apiRequest } from "./client";
import { allPages, MAX_PAGE_SIZE, resource, withQuery, type QueryOf } from "./query";
import type { paths } from "./schema";
import type {
  Item,
  ItemRow,
  ItemCreate,
  ItemPatch,
  Location,
  Page,
  Supplier,
  SupplierCreate,
  SupplierPart,
  SupplierPartCreate,
  SupplierPartPatch,
  SupplierPatch,
  Unit,
} from "./types";

export type ItemQuery = QueryOf<"/api/items/">;
export type SupplierQuery = QueryOf<"/api/suppliers/">;
export type ItemOrdering = NonNullable<ItemQuery["ordering"]>[number];
export type PartQuery = QueryOf<"/api/supplier-parts/">;
export type PartOrdering = NonNullable<PartQuery["ordering"]>[number];
export type SupplierOrdering = NonNullable<SupplierQuery["ordering"]>[number];

const ITEMS = "/api/items/" satisfies keyof paths;
const SUPPLIERS = "/api/suppliers/" satisfies keyof paths;
const PARTS = "/api/supplier-parts/" satisfies keyof paths;
const LOCATIONS = "/api/locations/" satisfies keyof paths;
const UNITS = "/api/units/" satisfies keyof paths;

export function listItems(query: ItemQuery, signal?: AbortSignal): Promise<Page<ItemRow>> {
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

export const supplierParts = resource<SupplierPart, PartQuery, SupplierPartCreate, SupplierPartPatch>(PARTS);

export function allItems(query: Pick<ItemQuery, "is_active">, signal?: AbortSignal): Promise<Item[]> {
  return allPages((page) => listItems({ ...query, ordering: ["sku"], page, page_size: MAX_PAGE_SIZE }, signal));
}

export function allSuppliers(query: Pick<SupplierQuery, "is_active">, signal?: AbortSignal): Promise<Supplier[]> {
  return allPages((page) => listSuppliers({ ...query, ordering: ["name"], page, page_size: MAX_PAGE_SIZE }, signal));
}

export function allSupplierParts(query: Pick<PartQuery, "item" | "supplier" | "is_active" | "ordering">, signal?: AbortSignal): Promise<SupplierPart[]> {
  return allPages((page) => supplierParts.list({ ...query, page, page_size: MAX_PAGE_SIZE }, signal));
}

export function allLocations(signal?: AbortSignal): Promise<Location[]> {
  return allPages((page) => apiRequest(withQuery(LOCATIONS, { page, page_size: MAX_PAGE_SIZE }), { signal }));
}
