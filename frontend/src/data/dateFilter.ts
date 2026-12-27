import type { TFunction } from "i18next";

import type { FilterField } from "./ListScreen";
import type { FilterSpec } from "./useListParams";

export const DATE_FILTERS: readonly FilterSpec[] = [{ name: "from" }, { name: "to" }];

export function dateFields(t: TFunction): Record<"from" | "to", FilterField> {
  return { from: { kind: "date", label: t("common.date_from") }, to: { kind: "date", label: t("common.date_to") } };
}
