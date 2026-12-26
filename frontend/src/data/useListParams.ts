import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router";

import type { Sort } from "../components/DataTable";
import { PAGE_SIZES } from "../components/Pager";

export const DEFAULT_PAGE_SIZE = 25;

export interface ListParams<Status extends string> {
  search: string;
  status: Status | "";
  unit: string;
  sort: Sort;
  page: number;
  pageSize: number;
}

interface ListParamsState<Status extends string> {
  params: ListParams<Status>;
  update: (patch: Partial<ListParams<Status>>) => void;
}

/** Filters, order and page live in the URL, so Back, reload and a shared link show the same list.
 * `statuses` are the values the status filter takes. Keep both arrays stable. */
export function useListParams<Status extends string>(sortKeys: readonly string[], statuses: readonly Status[]): ListParamsState<Status> {
  const [query, setQuery] = useSearchParams();
  const defaultSort = sortKeys[0] ?? "";

  const params = useMemo<ListParams<Status>>(() => {
    const status = query.get("status");
    const rawSort = query.get("sort") ?? "";
    const key = rawSort.replace(/^-/, "");
    const page = Number(query.get("page"));
    const pageSize = Number(query.get("size"));
    return {
      search: query.get("q") ?? "",
      status: statuses.find((value) => value === status) ?? "",
      unit: query.get("unit") ?? "",
      sort: sortKeys.includes(key) ? { key, direction: rawSort.startsWith("-") ? "desc" : "asc" } : { key: defaultSort, direction: "asc" },
      page: Number.isSafeInteger(page) && page >= 1 ? page : 1,
      pageSize: PAGE_SIZES.includes(pageSize) ? pageSize : DEFAULT_PAGE_SIZE,
    };
  }, [query, sortKeys, statuses, defaultSort]);

  const update = useCallback(
    (patch: Partial<ListParams<Status>>): void => {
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
