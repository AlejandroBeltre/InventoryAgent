import type { TFunction } from "i18next";

import type { FilterField, ListQuery } from "./ListScreen";
import type { FilterSpec } from "./useListParams";

export const STATUS_FILTER: FilterSpec = { name: "status", values: ["active", "inactive"] };

export function statusField(t: TFunction): FilterField {
  return {
    kind: "select",
    label: t("common.filter_status"),
    options: [
      { value: "active", label: t("common.active") },
      { value: "inactive", label: t("common.inactive") },
    ],
  };
}

export function isActiveOf(filters: ListQuery<unknown>["filters"]): boolean | undefined {
  return filters["status"] === undefined ? undefined : filters["status"] === "active";
}
