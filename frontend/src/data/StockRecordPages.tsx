import type React from "react";
import { useTranslation } from "react-i18next";

import { allItems } from "../api/catalog";
import { stockAdjustments, stockCounts, stockouts } from "../api/history";
import type { AdjustmentReason, CountSource, Item, StockAdjustment, StockAdjustmentCreate, StockCount, StockCountCreate, Stockout, StockoutCreate } from "../api/types";
import { CheckboxField, DateField, SelectField, TextAreaField } from "../components/Field";
import { plainDecimal } from "../i18n/decimals";
import { changedOnly, checkChosen, checkQuantity, problems, QUANTITY_DECIMALS } from "./checks";
import { chosen, itemOf, withCurrent, type ItemChoice } from "./choices";
import { HistoryNotes } from "./HistoryNotes";
import { ItemField } from "./ItemField";
import { QuantityField } from "./QuantityField";
import { useRecordForm } from "./recordForm";
import { ExistingRecord, NewRecord, RecordScreen, useSaved } from "./RecordScreen";

const PATH = "/stock";
const SOURCES: readonly CountSource[] = ["count", "system"];
const REASONS: readonly AdjustmentReason[] = ["damage", "loss", "found", "correction", "other"];
const NOTE_MAX = 500;

type Body<Create> = Omit<Create, "location" | "use_default_location">;

// Past records of an item that is inactive by now are still recorded, so every item is offered.
const loadItems = (signal: AbortSignal): Promise<Item[]> => allItems({}, signal);

// ---- counts ------------------------------------------------------------------------------------

interface CountValues {
  item: string;
  as_of_date: string;
  on_hand: string;
  source: CountSource | "";
  is_stockout: boolean;
}

function countBody(values: CountValues): Body<StockCountCreate> {
  if (values.source === "") {
    throw new Error("The form must be valid before a count is sent");
  }
  return { item: Number(values.item), as_of_date: values.as_of_date, on_hand: values.on_hand, source: values.source, is_stockout: values.is_stockout };
}

function CountForm({ row, items }: { row: StockCount | null; items: ItemChoice[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { onSaved, onLeave } = useSaved(PATH, "?tab=counts");
  const form = useRecordForm<CountValues>({
    initial:
      row === null
        ? { item: "", as_of_date: "", on_hand: "", source: "count", is_stockout: false }
        : { item: String(row.item), as_of_date: row.as_of_date, on_hand: plainDecimal(row.on_hand), source: row.source, is_stockout: row.is_stockout },
    labels: { item: "field.item", as_of_date: "field.as_of_date", on_hand: "field.on_hand", source: "field.source", is_stockout: "field.is_stockout" },
    validate: (values) =>
      problems({ item: checkChosen(values.item), as_of_date: checkChosen(values.as_of_date), on_hand: checkQuantity(values.on_hand, "count"), source: checkChosen(values.source) }),
    save: (values, initial) => (row === null ? stockCounts.create({ ...countBody(values), use_default_location: true }) : stockCounts.update(row.id, changedOnly(countBody(values), countBody(initial)))),
    linked: ["on_hand", "is_stockout"], // the server refuses a count above 0 marked out of stock
    uniqueField: "as_of_date",
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;
  return (
    <RecordScreen titleKey={row === null ? "stock.new_count" : "stock.count_edit_title"} form={form} onLeave={onLeave} notice={<HistoryNotes />}>
      {(disabled) => (
        <>
          <ItemField id={fieldId("item")} items={items} value={values.item} onChange={(v) => { set("item", v); }} error={errorsOf("item")} disabled={disabled} />
          <DateField id={fieldId("as_of_date")} label={t("field.as_of_date")} value={values.as_of_date} onChange={(v) => { set("as_of_date", v); }} error={errorsOf("as_of_date")} required disabled={disabled} />
          <QuantityField
            id={fieldId("on_hand")}
            label={t("field.on_hand")}
            hint={t("hint.on_hand", { decimals: QUANTITY_DECIMALS })}
            rule="count"
            unit={chosen(items, values.item)?.stock_unit ?? null}
            value={values.on_hand}
            onChange={(v) => { set("on_hand", v); }}
            error={errorsOf("on_hand")}
            disabled={disabled}
          />
          <SelectField
            id={fieldId("source")}
            label={t("field.source")}
            value={values.source}
            options={SOURCES.map((source) => ({ value: source, label: t(`source.${source}`) }))}
            onChange={(v) => { set("source", v as CountValues["source"]); }}
            error={errorsOf("source")}
            required
            disabled={disabled}
          />
          <CheckboxField id={fieldId("is_stockout")} label={t("field.is_stockout")} hint={t("hint.is_stockout")} checked={values.is_stockout} onChange={(v) => { set("is_stockout", v); }} error={errorsOf("is_stockout")} disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

export function NewCountPage(): React.JSX.Element {
  return (
    <NewRecord titleKey="stock.new_count" loadChoices={loadItems}>
      {(items) => <CountForm row={null} items={items} />}
    </NewRecord>
  );
}

export function CountPage(): React.JSX.Element {
  return (
    <ExistingRecord titleKey="stock.count_edit_title" get={stockCounts.get} loadChoices={loadItems}>
      {(row, items) => <CountForm row={row} items={withCurrent(items, itemOf(row))} />}
    </ExistingRecord>
  );
}

// ---- adjustments -------------------------------------------------------------------------------

interface AdjustmentValues {
  item: string;
  date: string;
  delta: string;
  reason: AdjustmentReason | "";
  note: string;
}

function adjustmentBody(values: AdjustmentValues): Body<StockAdjustmentCreate> {
  if (values.reason === "") {
    throw new Error("The form must be valid before an adjustment is sent");
  }
  return { item: Number(values.item), date: values.date, delta: values.delta, reason: values.reason, note: values.note };
}

function AdjustmentForm({ row, items }: { row: StockAdjustment | null; items: ItemChoice[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { onSaved, onLeave } = useSaved(PATH, "?tab=adjustments");
  const form = useRecordForm<AdjustmentValues>({
    initial:
      row === null
        ? { item: "", date: "", delta: "", reason: "", note: "" }
        : { item: String(row.item), date: row.date, delta: plainDecimal(row.delta), reason: row.reason, note: row.note },
    labels: { item: "field.item", date: "field.date", delta: "field.delta", reason: "field.reason", note: "field.note" },
    validate: (values) =>
      problems({
        item: checkChosen(values.item),
        date: checkChosen(values.date),
        delta: checkQuantity(values.delta, "change"),
        reason: values.reason === "" ? [{ key: "val.reason_required" }] : undefined,
        note: [...values.note].length > NOTE_MAX ? [{ key: "val.max_length", values: { max: NOTE_MAX } }] : undefined,
      }),
    save: (values, initial) =>
      row === null ? stockAdjustments.create({ ...adjustmentBody(values), use_default_location: true }) : stockAdjustments.update(row.id, changedOnly(adjustmentBody(values), adjustmentBody(initial))),
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;
  return (
    <RecordScreen titleKey={row === null ? "stock.new_adjustment" : "stock.adjustment_edit_title"} form={form} onLeave={onLeave} notice={<HistoryNotes />}>
      {(disabled) => (
        <>
          <ItemField id={fieldId("item")} items={items} value={values.item} onChange={(v) => { set("item", v); }} error={errorsOf("item")} disabled={disabled} />
          <DateField id={fieldId("date")} label={t("field.date")} value={values.date} onChange={(v) => { set("date", v); }} error={errorsOf("date")} required disabled={disabled} />
          <QuantityField
            id={fieldId("delta")}
            label={t("field.delta")}
            hint={t("hint.delta", { decimals: QUANTITY_DECIMALS })}
            rule="change"
            unit={chosen(items, values.item)?.stock_unit ?? null}
            value={values.delta}
            onChange={(v) => { set("delta", v); }}
            error={errorsOf("delta")}
            disabled={disabled}
          />
          <SelectField
            id={fieldId("reason")}
            label={t("field.reason")}
            value={values.reason}
            options={REASONS.map((reason) => ({ value: reason, label: t(`reason.${reason}`) }))}
            onChange={(v) => { set("reason", v as AdjustmentValues["reason"]); }}
            error={errorsOf("reason")}
            required
            disabled={disabled}
          />
          <TextAreaField id={fieldId("note")} label={t("field.note")} hint={t("hint.note")} value={values.note} onChange={(v) => { set("note", v); }} error={errorsOf("note")} disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

export function NewAdjustmentPage(): React.JSX.Element {
  return (
    <NewRecord titleKey="stock.new_adjustment" loadChoices={loadItems}>
      {(items) => <AdjustmentForm row={null} items={items} />}
    </NewRecord>
  );
}

export function AdjustmentPage(): React.JSX.Element {
  return (
    <ExistingRecord titleKey="stock.adjustment_edit_title" get={stockAdjustments.get} loadChoices={loadItems}>
      {(row, items) => <AdjustmentForm row={row} items={withCurrent(items, itemOf(row))} />}
    </ExistingRecord>
  );
}

// ---- stockouts ---------------------------------------------------------------------------------

interface StockoutValues {
  item: string;
  start_date: string;
  end_date: string;
}

const stockoutBody = (values: StockoutValues): Body<StockoutCreate> => ({
  item: Number(values.item),
  start_date: values.start_date,
  end_date: values.end_date === "" ? null : values.end_date,
});

function StockoutForm({ row, items }: { row: Stockout | null; items: ItemChoice[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { onSaved, onLeave } = useSaved(PATH, "?tab=stockouts");
  const form = useRecordForm<StockoutValues>({
    initial: row === null ? { item: "", start_date: "", end_date: "" } : { item: String(row.item), start_date: row.start_date, end_date: row.end_date ?? "" },
    labels: { item: "field.item", start_date: "field.start_date", end_date: "field.end_date" },
    validate: (values) =>
      problems({
        item: checkChosen(values.item),
        start_date: checkChosen(values.start_date),
        // ISO dates of the same length compare as text.
        end_date: values.end_date !== "" && values.start_date !== "" && values.end_date < values.start_date ? [{ key: "val.end_before_start" }] : undefined,
      }),
    save: (values, initial) => (row === null ? stockouts.create({ ...stockoutBody(values), use_default_location: true }) : stockouts.update(row.id, changedOnly(stockoutBody(values), stockoutBody(initial)))),
    uniqueField: "start_date",
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;
  return (
    <RecordScreen titleKey={row === null ? "stock.new_stockout" : "stock.stockout_edit_title"} form={form} onLeave={onLeave} notice={<HistoryNotes />}>
      {(disabled) => (
        <>
          <ItemField id={fieldId("item")} items={items} value={values.item} onChange={(v) => { set("item", v); }} error={errorsOf("item")} disabled={disabled} />
          <DateField id={fieldId("start_date")} label={t("field.start_date")} value={values.start_date} onChange={(v) => { set("start_date", v); }} error={errorsOf("start_date")} required disabled={disabled} />
          <DateField id={fieldId("end_date")} label={t("field.end_date")} hint={t("hint.end_date")} value={values.end_date} onChange={(v) => { set("end_date", v); }} error={errorsOf("end_date")} disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

export function NewStockoutPage(): React.JSX.Element {
  return (
    <NewRecord titleKey="stock.new_stockout" loadChoices={loadItems}>
      {(items) => <StockoutForm row={null} items={items} />}
    </NewRecord>
  );
}

export function StockoutPage(): React.JSX.Element {
  return (
    <ExistingRecord titleKey="stock.stockout_edit_title" get={stockouts.get} loadChoices={loadItems}>
      {(row, items) => <StockoutForm row={row} items={withCurrent(items, itemOf(row))} />}
    </ExistingRecord>
  );
}
