// Helpers shared by the endpoint functions: query strings, whole lists and the four calls every
// record has. Paths are checked against the generated schema by their callers.

import { apiRequest } from "./client";
import type { paths } from "./schema";
import type { Page } from "./types";

export type QueryOf<P extends keyof paths> = paths[P] extends { get: { parameters: { query?: infer Q } } } ? NonNullable<Q> : never;

/** The API's largest page (backend/catalog/pagination.py MAX_PAGE_SIZE). */
export const MAX_PAGE_SIZE = 100;
const PARALLEL_PAGES = 4;

export function withQuery(path: string, query: object): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query) as [string, unknown][]) {
    if (value !== undefined) {
      params.set(name, Array.isArray(value) ? value.join(",") : String(value));
    }
  }
  const text = params.toString();
  return text === "" ? path : `${path}?${text}`;
}

export interface Resource<Row, Query, Create, Patch> {
  list: (query: Query, signal?: AbortSignal) => Promise<Page<Row>>;
  get: (id: number, signal?: AbortSignal) => Promise<Row>;
  create: (body: Create) => Promise<Row>;
  /** PATCH: only the fields given are written, so a colleague's change to another field survives. */
  update: (id: number, body: Patch) => Promise<Row>;
}

export function resource<Row, Query extends object, Create, Patch>(path: string): Resource<Row, Query, Create, Patch> {
  return {
    list: (query, signal) => apiRequest(withQuery(path, query), { signal }),
    get: (id, signal) => apiRequest(`${path}${id}/`, { signal }),
    create: (body) => apiRequest(path, { method: "POST", body }),
    update: (id, body) => apiRequest(`${path}${id}/`, { method: "PATCH", body }),
  };
}

const ATTEMPTS = 3;

/**
 * Every row of a list, for a select. A failed page fails the whole. A row that enters or leaves the
 * list between two pages moves the others, so one could be missed: then everything is read again,
 * and after a few tries it fails. A select never silently lacks rows.
 */
export async function allPages<Row extends { id: number }>(fetchPage: (page: number) => Promise<Page<Row>>): Promise<Row[]> {
  for (let attempt = 1; attempt <= ATTEMPTS; attempt += 1) {
    const rows = await readPages(fetchPage);
    if (rows !== null) {
      return rows;
    }
  }
  throw new Error(`The list kept changing while it was read (${String(ATTEMPTS)} attempts)`);
}

/** All pages once, or null when they do not add up to the count every page gave. */
async function readPages<Row extends { id: number }>(fetchPage: (page: number) => Promise<Page<Row>>): Promise<Row[] | null> {
  const first = await fetchPage(1);
  const pages = Math.ceil(first.count / MAX_PAGE_SIZE);
  const rows = new Map(first.results.map((row) => [row.id, row]));
  let steady = true;
  for (let start = 2; start <= pages; start += PARALLEL_PAGES) {
    const batch = Array.from({ length: Math.min(PARALLEL_PAGES, pages - start + 1) }, (_, index) => fetchPage(start + index));
    for (const { count, results } of await Promise.all(batch)) {
      steady &&= count === first.count;
      results.forEach((row) => rows.set(row.id, row));
    }
  }
  return steady && rows.size === first.count ? [...rows.values()] : null;
}
