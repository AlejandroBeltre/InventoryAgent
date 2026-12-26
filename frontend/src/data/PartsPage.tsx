import type React from "react";
import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";

import { allSuppliers, supplierParts, type PartOrdering, type PartQuery } from "../api/catalog";
import type { SupplierPart } from "../api/types";
import { useLanguage } from "../i18n/useLanguage";
import { namedOptions } from "./choices";
import { ImportLink } from "./ImportLink";
import { ListScreen, type ListDefinition } from "./ListScreen";
import { partColumns, partName } from "./partColumns";
import { isActiveOf, STATUS_FILTER, statusField } from "./statusFilter";
import { usePartButtons } from "./usePartButtons";
import { useLoad } from "./useLoad";

const LIST: ListDefinition<SupplierPart, PartOrdering> = {
  path: "/supplier-parts",
  orderings: {
    supplier: { asc: "supplier_name", desc: "-supplier_name" },
    item: { asc: "item_sku", desc: "-item_sku" },
    moq: { asc: "moq", desc: "-moq" },
    lead_time: { asc: "lead_time_days", desc: "-lead_time_days" },
    unit_cost: { asc: "unit_cost", desc: "-unit_cost" },
    status: { asc: "-is_active", desc: "is_active" }, // ascending shows the active ones first
  },
  filters: [{ name: "supplier" }, STATUS_FILTER],
  // The text of the URL goes as it is: the server refuses what is not an id (400); nothing is read as another number.
  load: ({ filters, ...query }, signal) =>
    supplierParts.list({ ...query, is_active: isActiveOf(filters), supplier: filters["supplier"] as unknown as PartQuery["supplier"] }, signal),
};

export function PartsPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const suppliers = useLoad(useCallback((signal: AbortSignal) => allSuppliers({}, signal), []));
  const columns = useMemo(() => partColumns(t, language, ["supplier", "item", "moq", "pack", "lead_time", "unit_cost", "status"], true), [t, language]);
  return (
    <ListScreen<SupplierPart, PartOrdering>
      definition={LIST}
      copy={{
        title: "parts.title",
        create: "parts.add",
        searchPlaceholder: "parts.search_placeholder",
        emptyTitle: "parts.empty_title",
        emptyBody: "parts.empty_body",
      }}
      columns={columns}
      rowName={partName}
      useRowButtons={usePartButtons}
      filterFields={{
        supplier: suppliers.data === null ? undefined : { kind: "select", label: t("field.supplier"), options: namedOptions(suppliers.data) },
        status: statusField(t),
      }}
      emptyAction={<ImportLink />}
    />
  );
}
