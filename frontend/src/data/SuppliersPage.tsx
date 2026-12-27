import type React from "react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";

import { listSuppliers, updateSupplier, type SupplierOrdering } from "../api/catalog";
import type { Supplier } from "../api/types";
import type { Column } from "../components/DataTable";
import { ListScreen, StatusPill, type ListDefinition } from "./ListScreen";
import { isActiveOf, STATUS_FILTER, statusField } from "./statusFilter";
import { useActivation } from "./useActivation";

const LIST: ListDefinition<Supplier, SupplierOrdering> = {
  path: "/suppliers",
  orderings: {
    name: { asc: "name", desc: "-name" },
    status: { asc: "-is_active", desc: "is_active" }, // ascending shows the active ones first
  },
  filters: [STATUS_FILTER],
  load: ({ filters, ...query }, signal) => listSuppliers({ ...query, is_active: isActiveOf(filters) }, signal),
};

const setActive = (id: number, active: boolean): Promise<Supplier> => updateSupplier(id, { is_active: active });
const rowName = (supplier: Supplier): string => supplier.name;

function useSupplierButtons(reload: () => void): ReturnType<typeof useActivation<Supplier>> {
  return useActivation<Supplier>({ rowName, titleKey: "suppliers.deactivate_title", bodyKey: "suppliers.deactivate_body", setActive, onChanged: reload });
}

export function SuppliersPage(): React.JSX.Element {
  const { t } = useTranslation();
  const columns = useMemo<Column<Supplier>[]>(
    () => [
      { key: "name", label: "field.name", sortable: true, cell: (supplier) => supplier.name },
      { key: "status", label: "field.status", sortable: true, cell: (supplier) => <StatusPill active={supplier.is_active} /> },
    ],
    [],
  );
  return (
    <ListScreen<Supplier, SupplierOrdering>
      definition={LIST}
      copy={{
        title: "suppliers.title",
        create: "suppliers.new",
        searchPlaceholder: "suppliers.search_placeholder",
        emptyTitle: "suppliers.empty_title",
        emptyBody: "suppliers.empty_body",
      }}
      columns={columns}
      rowName={rowName}
      useRowButtons={useSupplierButtons}
      filterFields={{ status: statusField(t) }}
    />
  );
}
