import type React from "react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";

import { purchases, type OrderingOf, type PurchaseQuery } from "../api/history";
import type { Purchase } from "../api/types";
import type { Column } from "../components/DataTable";
import { amountText, totalText } from "../i18n/decimals";
import { formatDate } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { DateCell, ItemCell, QuantityCell } from "./cells";
import { DATE_FILTERS, dateFields } from "./dateFilter";
import { HistoryNotes } from "./HistoryNotes";
import { ImportLink } from "./ImportLink";
import { ListScreen, type ListDefinition } from "./ListScreen";

const LIST: ListDefinition<Purchase, OrderingOf<PurchaseQuery>> = {
  path: "/purchases",
  orderings: {
    ordered: { asc: "ordered_date", desc: "-ordered_date" },
    item: { asc: "item_sku", desc: "-item_sku" },
    supplier: { asc: "supplier_name", desc: "-supplier_name" },
    quantity: { asc: "quantity", desc: "-quantity" },
    unit_cost: { asc: "unit_cost", desc: "-unit_cost" },
    received: { asc: "received_date", desc: "-received_date" },
  },
  defaultDirection: "desc", // newest first
  filters: [{ name: "status", values: ["pending", "received"] }, ...DATE_FILTERS],
  load: ({ filters, ...query }, signal) =>
    purchases.list(
      { ...query, received: filters["status"] === undefined ? undefined : filters["status"] === "received", date_from: filters["from"], date_to: filters["to"] },
      signal,
    ),
};

/** Derived from the received date, never stored. */
function ReceivedPill({ received }: { received: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  return <span className={`badge badge-${received ? "success" : "warning"}`}>{t(received ? "purch.status_received" : "purch.status_pending")}</span>;
}

export function PurchasesPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const columns = useMemo<Column<Purchase>[]>(
    () => [
      { key: "ordered", label: "field.ordered_date", sortable: true, cell: (row) => <DateCell value={row.ordered_date} /> },
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.item_sku} name={row.item_name} /> },
      { key: "supplier", label: "field.supplier", sortable: true, cell: (row) => row.supplier_name },
      { key: "quantity", label: "field.quantity", sortable: true, numeric: true, cell: (row) => <QuantityCell value={row.quantity} unit={row.item_stock_unit} /> },
      { key: "unit_cost", label: "field.unit_cost", sortable: true, numeric: true, cell: (row) => amountText(row.unit_cost, language) },
      { key: "total", label: "field.total", numeric: true, cell: (row) => totalText(row.quantity, row.unit_cost, language) },
      { key: "received", label: "field.received_date", sortable: true, cell: (row) => <DateCell value={row.received_date} /> },
      { key: "status", label: "field.status", cell: (row) => <ReceivedPill received={row.received_date !== null} /> },
    ],
    [language],
  );
  return (
    <ListScreen<Purchase, OrderingOf<PurchaseQuery>>
      definition={LIST}
      copy={{ title: "purch.title", create: "purch.new", searchPlaceholder: "purch.search_placeholder", emptyTitle: "purch.empty_title", emptyBody: "purch.empty_body" }}
      columns={columns}
      rowName={(row) => `${row.item_name}, ${formatDate(row.ordered_date, language)}`}
      filterFields={{
        status: {
          kind: "select",
          label: t("common.filter_status"),
          options: [
            { value: "pending", label: t("purch.status_pending") },
            { value: "received", label: t("purch.status_received") },
          ],
        },
        ...dateFields(t),
      }}
      emptyAction={<ImportLink />}
      notice={<HistoryNotes deletion />}
    />
  );
}
