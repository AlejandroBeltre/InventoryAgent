import type { TFunction } from "i18next";
import { Link } from "react-router";

import type { SupplierPart } from "../api/types";
import type { Column } from "../components/DataTable";
import { packText } from "../i18n/decimals";
import { formatNumber } from "../i18n/format";
import type { Language } from "../i18n/language";
import { AmountCell, ItemCell, QuantityCell } from "./cells";
import { StatusPill } from "./ListScreen";

type PartColumn = "supplier" | "item" | "item_link" | "moq" | "pack" | "lead_time" | "unit_cost" | "status";

/** The columns of a supplier part, for the list and for the tables on items and suppliers. */
export function partColumns(t: TFunction, language: Language, keys: readonly PartColumn[], sortable = false): Column<SupplierPart>[] {
  const columns: Record<PartColumn, Column<SupplierPart>> = {
    supplier: { key: "supplier", label: "field.supplier", sortable, cell: (part) => part.supplier_name },
    item: { key: "item", label: "field.item", sortable, cell: (part) => <ItemCell sku={part.item_sku} name={part.item_name} /> },
    item_link: {
      key: "item",
      label: "field.item",
      sortable,
      cell: (part) => (
        <Link to={`/items/${part.item}`}>
          <ItemCell sku={part.item_sku} name={part.item_name} />
        </Link>
      ),
    },
    moq: { key: "moq", label: "field.moq", sortable, numeric: true, cell: (part) => <QuantityCell value={part.moq} unit={part.item_stock_unit} /> },
    pack: { key: "pack", label: "field.pack", cell: (part) => packText(t, language, part.pack_size, part.item_stock_unit, part.pack_unit) },
    lead_time: { key: "lead_time", label: "field.lead_time", sortable, numeric: true, cell: (part) => formatNumber(part.lead_time_days, language) },
    unit_cost: { key: "unit_cost", label: "field.unit_cost", sortable, numeric: true, cell: (part) => <AmountCell value={part.unit_cost} /> },
    status: { key: "status", label: "field.status", sortable, cell: (part) => <StatusPill active={part.is_active} /> },
  };
  return keys.map((key) => columns[key]);
}

export const partName = (part: SupplierPart): string => `${part.supplier_name} / ${part.item_name}`;
