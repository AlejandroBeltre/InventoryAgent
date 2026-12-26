import type React from "react";
import { useMemo } from "react";

import { listSuppliers, updateSupplier, type SupplierOrdering } from "../api/catalog";
import type { Supplier } from "../api/types";
import type { Column } from "../components/DataTable";
import { ListScreen, StatusPill, type ListQuery } from "./ListScreen";

const ORDERINGS = {
  name: { asc: "name", desc: "-name" },
  status: { asc: "-is_active", desc: "is_active" }, // ascending shows the active ones first
} as const satisfies Record<string, Record<"asc" | "desc", SupplierOrdering>>;

const load = ({ search, is_active, ordering, page, page_size }: ListQuery<SupplierOrdering>, signal: AbortSignal): ReturnType<typeof listSuppliers> =>
  listSuppliers({ search, is_active, ordering, page, page_size }, signal);

const setActive = (id: number, active: boolean): Promise<Supplier> => updateSupplier(id, { is_active: active });

export function SuppliersPage(): React.JSX.Element {
  const columns = useMemo<Column<Supplier>[]>(
    () => [
      { key: "name", label: "field.name", sortable: true, cell: (supplier) => supplier.name },
      { key: "status", label: "field.status", sortable: true, cell: (supplier) => <StatusPill active={supplier.is_active} /> },
    ],
    [],
  );
  return (
    <ListScreen<Supplier, SupplierOrdering>
      path="/suppliers"
      copy={{
        title: "suppliers.title",
        create: "suppliers.new",
        searchPlaceholder: "suppliers.search_placeholder",
        emptyTitle: "suppliers.empty_title",
        emptyBody: "suppliers.empty_body",
        deactivateTitle: "suppliers.deactivate_title",
        deactivateBody: "suppliers.deactivate_body",
      }}
      columns={columns}
      orderings={ORDERINGS}
      load={load}
      setActive={setActive}
    />
  );
}
