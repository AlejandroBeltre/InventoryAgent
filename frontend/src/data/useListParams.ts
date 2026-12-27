import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";

import type { Sort, SortDirection } from "../components/DataTable";
import { PAGE_SIZES } from "../components/Pager";

export const DEFAULT_PAGE_SIZE = 25;

/** A filter kept in the URL under `name`. With `values`, anything else in the URL counts as "no filter". */
export interface FilterSpec {
  name: string;
  values?: readonly string[];
}

/** What of a list the URL holds. Keep it stable (module level). */
export interface ListSpec {
  sortKeys: readonly string[];
  /** Direction of the first sort key when the URL names none. */
  defaultDirection: SortDirection;
  filters: readonly FilterSpec[];
  /** Part of the address of this list, kept on every change: the tab of a page with several lists. */
  fixed?: Readonly<Record<string, string>>;
}

export interface ListParams {
  search: string;
  /** One entry per filter of the spec; "" is no filter. */
  filters: Readonly<Record<string, string>>;
  sort: Sort;
  page: number;
  pageSize: number;
}

/** Filters, order and page live in the URL, so Back, reload and a shared link show the same list. */
export function useListParams(spec: ListSpec): { params: ListParams; update: (patch: Partial<ListParams>) => void } {
  const [query, setQuery] = useSearchParams();
  const { sortKeys, defaultDirection, filters, fixed } = spec;
  const defaultKey = sortKeys[0] ?? "";

  const params = useMemo<ListParams>(() => {
    const rawSort = query.get("sort") ?? "";
    const key = rawSort.replace(/^-/, "");
    const page = Number(query.get("page"));
    const pageSize = Number(query.get("size"));
    const read = ({ name, values }: FilterSpec): [string, string] => {
      const value = query.get(name) ?? "";
      return [name, values === undefined || values.includes(value) ? value : ""];
    };
    return {
      search: query.get("q") ?? "",
      filters: Object.fromEntries(filters.map(read)),
      sort: sortKeys.includes(key) ? { key, direction: rawSort.startsWith("-") ? "desc" : "asc" } : { key: defaultKey, direction: defaultDirection },
      page: Number.isSafeInteger(page) && page >= 1 ? page : 1,
      pageSize: PAGE_SIZES.includes(pageSize) ? pageSize : DEFAULT_PAGE_SIZE,
    };
  }, [query, sortKeys, filters, defaultKey, defaultDirection]);

  const update = useCallback(
    (patch: Partial<ListParams>): void => {
      // Any change other than the page itself starts again at page 1 (components.md).
      const next = { ...params, page: 1, ...patch };
      const sortText = ({ key, direction }: Sort): string => `${direction === "desc" ? "-" : ""}${key}`;
      const entries: [string, string, boolean][] = [
        ...Object.entries(fixed ?? {}).map(([name, value]): [string, string, boolean] => [name, value, true]),
        ["q", next.search, next.search !== ""],
        ...filters.map(({ name }): [string, string, boolean] => [name, next.filters[name] ?? "", (next.filters[name] ?? "") !== ""]),
        ["sort", sortText(next.sort), sortText(next.sort) !== sortText({ key: defaultKey, direction: defaultDirection })],
        ["page", String(next.page), next.page !== 1],
        ["size", String(next.pageSize), next.pageSize !== DEFAULT_PAGE_SIZE],
      ];
      setQuery(new URLSearchParams(entries.filter(([, , keep]) => keep).map(([name, value]) => [name, value])), { replace: true });
    },
    [params, setQuery, filters, fixed, defaultKey, defaultDirection],
  );

  return { params, update };
}
