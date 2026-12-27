import type React from "react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";

import { allItems } from "../api/catalog";
import { sales, type OrderingOf, type SaleQuery } from "../api/history";
import type { Item, Sale, SaleCreate } from "../api/types";
import type { Column } from "../components/DataTable";
import { DateField, TextField } from "../components/Field";
import { amountText, plainDecimal } from "../i18n/decimals";
import { formatDate } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { DateCell, ItemCell, NOTHING, QuantityCell } from "./cells";
import { changedOnly, checkChosen, checkCost, checkQuantity, problems, QUANTITY_DECIMALS } from "./checks";
import { chosen, itemOf, withCurrent, type ItemChoice } from "./choices";
import { DATE_FILTERS, dateFields } from "./dateFilter";
import { HistoryNotes } from "./HistoryNotes";
import { ImportLink } from "./ImportLink";
import { ItemField } from "./ItemField";
import { ListScreen, type ListDefinition } from "./ListScreen";
import { QuantityField } from "./QuantityField";
import { useRecordForm } from "./recordForm";
import { ExistingRecord, NewRecord, RecordScreen, useSaved } from "./RecordScreen";

const PATH = "/sales";

const LIST: ListDefinition<Sale, OrderingOf<SaleQuery>> = {
  path: PATH,
  orderings: {
    date: { asc: "date", desc: "-date" },
    item: { asc: "item_sku", desc: "-item_sku" },
    quantity: { asc: "quantity", desc: "-quantity" },
    unit_price: { asc: "unit_price", desc: "-unit_price" },
  },
  defaultDirection: "desc", // newest first
  filters: DATE_FILTERS,
  load: ({ filters, ...query }, signal) => sales.list({ ...query, date_from: filters["from"], date_to: filters["to"] }, signal),
};

export function SalesPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const columns = useMemo<Column<Sale>[]>(
    () => [
      { key: "date", label: "field.date", sortable: true, cell: (sale) => <DateCell value={sale.date} /> },
      { key: "item", label: "field.item", sortable: true, cell: (sale) => <ItemCell sku={sale.item_sku} name={sale.item_name} /> },
      { key: "quantity", label: "field.quantity", sortable: true, numeric: true, cell: (sale) => <QuantityCell value={sale.quantity} unit={sale.item_stock_unit} /> },
      { key: "unit_price", label: "field.unit_price", sortable: true, numeric: true, cell: (sale) => (sale.unit_price === null ? NOTHING : amountText(sale.unit_price, language)) },
    ],
    [language],
  );
  return (
    <ListScreen<Sale, OrderingOf<SaleQuery>>
      definition={LIST}
      copy={{ title: "sales.title", create: "sales.new", searchPlaceholder: "items.search_placeholder", emptyTitle: "sales.empty_title", emptyBody: "sales.empty_body" }}
      columns={columns}
      rowName={(sale) => `${sale.item_name}, ${formatDate(sale.date, language)}`}
      filterFields={dateFields(t)}
      emptyAction={<ImportLink />}
      notice={<HistoryNotes deletion />}
    />
  );
}

interface SaleValues {
  date: string;
  item: string;
  quantity: string;
  unit_price: string;
}

function toBody(values: SaleValues): Omit<SaleCreate, "location" | "use_default_location"> {
  return { date: values.date, item: Number(values.item), quantity: values.quantity, unit_price: values.unit_price === "" ? null : values.unit_price };
}

function SaleForm({ sale, items }: { sale: Sale | null; items: ItemChoice[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { onSaved, onLeave } = useSaved(PATH);
  const form = useRecordForm<SaleValues>({
    initial:
      sale === null
        ? { date: "", item: "", quantity: "", unit_price: "" }
        : { date: sale.date, item: String(sale.item), quantity: plainDecimal(sale.quantity), unit_price: sale.unit_price === null ? "" : plainDecimal(sale.unit_price) },
    labels: { date: "field.date", item: "field.item", quantity: "field.quantity", unit_price: "field.unit_price" },
    validate: (values) =>
      problems({
        date: checkChosen(values.date),
        item: checkChosen(values.item),
        quantity: checkQuantity(values.quantity, "positive"),
        unit_price: values.unit_price === "" ? undefined : checkCost(values.unit_price),
      }),
    save: (values, initial) => (sale === null ? sales.create({ ...toBody(values), use_default_location: true }) : sales.update(sale.id, changedOnly(toBody(values), toBody(initial)))),
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;
  return (
    <RecordScreen titleKey={sale === null ? "sales.new" : "sales.edit_title"} form={form} onLeave={onLeave} notice={<HistoryNotes />}>
      {(disabled) => (
        <>
          <DateField id={fieldId("date")} label={t("field.date")} value={values.date} onChange={(v) => { set("date", v); }} error={errorsOf("date")} required disabled={disabled} />
          <ItemField id={fieldId("item")} items={items} value={values.item} onChange={(v) => { set("item", v); }} error={errorsOf("item")} disabled={disabled} />
          <QuantityField
            id={fieldId("quantity")}
            label={t("field.quantity")}
            hint={t("hint.quantity", { decimals: QUANTITY_DECIMALS })}
            rule="positive"
            unit={chosen(items, values.item)?.stock_unit ?? null}
            value={values.quantity}
            onChange={(v) => { set("quantity", v); }}
            error={errorsOf("quantity")}
            disabled={disabled}
          />
          <TextField id={fieldId("unit_price")} label={t("field.unit_price")} hint={t("hint.unit_price")} value={values.unit_price} onChange={(v) => { set("unit_price", v); }} error={errorsOf("unit_price")} inputMode="decimal" autoComplete="off" disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

// Late sales of an item that is inactive by now are still recorded, so every item is offered.
const loadItems = (signal: AbortSignal): Promise<Item[]> => allItems({}, signal);

export function NewSalePage(): React.JSX.Element {
  return (
    <NewRecord titleKey="sales.new" loadChoices={loadItems}>
      {(items) => <SaleForm sale={null} items={items} />}
    </NewRecord>
  );
}

export function SalePage(): React.JSX.Element {
  return (
    <ExistingRecord titleKey="sales.edit_title" get={sales.get} loadChoices={loadItems}>
      {(sale, items) => <SaleForm sale={sale} items={withCurrent(items, itemOf(sale))} />}
    </ExistingRecord>
  );
}
