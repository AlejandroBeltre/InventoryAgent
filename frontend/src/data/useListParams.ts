import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";

import type { Sort } from "../components/DataTable";
import { PAGE_SIZES } from "../components/Pager";

export const DEFAULT_PAGE_SIZE = 25;

export type StatusFilter = "" | "active" | "inactive";

export interface ListParams {
  search: string;
  status: StatusFilter;
  unit: string;
  sort: Sort;
  page: number;
  pageSize: number;
}

/** Filters, order and page live in the URL, so Back, reload and a shared link show the same list. */
export function useListParams(sortKeys: readonly string[]): { params: ListParams; update: (patch: Partial<ListParams>) => void } {
  const [query, setQuery] = useSearchParams();
  const defaultSort = sortKeys[0] ?? "";

  const params = useMemo<ListParams>(() => {
    const status = query.get("status");
    const rawSort = query.get("sort") ?? "";
    const key = rawSort.replace(/^-/, "");
    const page = Number(query.get("page"));
    const pageSize = Number(query.get("size"));
    return {
      search: query.get("q") ?? "",
      status: status === "active" || status === "inactive" ? status : "",
      unit: query.get("unit") ?? "",
      sort: sortKeys.includes(key) ? { key, direction: rawSort.startsWith("-") ? "desc" : "asc" } : { key: defaultSort, direction: "asc" },
      page: Number.isSafeInteger(page) && page >= 1 ? page : 1,
      pageSize: PAGE_SIZES.includes(pageSize) ? pageSize : DEFAULT_PAGE_SIZE,
    };
  }, [query, sortKeys, defaultSort]);

  const update = useCallback(
    (patch: Partial<ListParams>): void => {
      // Any change other than the page itself starts again at page 1 (components.md).
      const next = { ...params, page: 1, ...patch };
      const sort = `${next.sort.direction === "desc" ? "-" : ""}${next.sort.key}`;
      const entries: [string, string, boolean][] = [
        ["q", next.search, next.search !== ""],
        ["status", next.status, next.status !== ""],
        ["unit", next.unit, next.unit !== ""],
        ["sort", sort, sort !== defaultSort],
        ["page", String(next.page), next.page !== 1],
        ["size", String(next.pageSize), next.pageSize !== DEFAULT_PAGE_SIZE],
      ];
      setQuery(new URLSearchParams(entries.filter(([, , keep]) => keep).map(([name, value]) => [name, value])), { replace: true });
    },
    [params, setQuery, defaultSort],
  );

  return { params, update };
}
