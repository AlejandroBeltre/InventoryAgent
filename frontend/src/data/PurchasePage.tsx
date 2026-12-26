import type React from "react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import { allItems, allSupplierParts, allSuppliers, supplierParts } from "../api/catalog";
import { purchases } from "../api/history";
import type { Item, Purchase, Supplier, SupplierPart } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { canEditData } from "../auth/roles";
import { DateField, SelectField, TextField } from "../components/Field";
import { packText } from "../i18n/decimals";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner } from "../shell/States";
import { changedOnly, QUANTITY_DECIMALS } from "./checks";
import { chosen, itemOf, namedOptions, withCurrent, type ItemChoice, type NamedChoice } from "./choices";
import { HistoryNotes } from "./HistoryNotes";
import { ItemField } from "./ItemField";
import { NEW_PURCHASE, purchaseBody, purchaseValues, validatePurchase, type PurchaseValues } from "./purchaseValues";
import { QuantityField } from "./QuantityField";
import { useRecordForm } from "./recordForm";
import { ExistingRecord, NewRecord, RecordScreen, useSaved } from "./RecordScreen";
import { useLoad } from "./useLoad";

const PATH = "/purchases";

interface PurchaseFormProps {
  row: Purchase | null;
  /** The supplier part the purchase was saved with. */
  part: SupplierPart | null;
  items: ItemChoice[];
  suppliers: NamedChoice[];
}

function PurchaseForm({ row, part, items, suppliers }: PurchaseFormProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { onSaved, onLeave } = useSaved(PATH);
  // Kept apart from the options: the part stays chosen, and visible, when the item changes under
  // it. The mismatch is then said on save, never cleared in silence.
  const [chosenPart, setChosenPart] = useState(part);
  const form = useRecordForm<PurchaseValues>({
    initial: row === null ? NEW_PURCHASE : purchaseValues(row),
    labels: {
      item: "field.item",
      supplier: "field.supplier",
      supplier_part: "field.supplier_part",
      ordered_date: "field.ordered_date",
      received_date: "field.received_date",
      quantity: "field.quantity",
      unit_cost: "field.unit_cost",
    },
    validate: (values) => validatePurchase(values, chosenPart),
    save: (values, initial) =>
      row === null ? purchases.create({ ...purchaseBody(values), use_default_location: true }) : purchases.update(row.id, changedOnly(purchaseBody(values), purchaseBody(initial))),
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;

  const { state } = useAuth();
  const canEdit = canEditData(state.user?.role ?? null);
  const item = values.item;
  const offered = useLoad(
    useCallback(
      // Purchases only offer active parts (flows.md S2-08 Supplier parts).
      (signal: AbortSignal) => (item === "" || !canEdit ? Promise.resolve([]) : allSupplierParts({ item: Number(item), is_active: true, ordering: ["supplier_name"] }, signal)),
      [item, canEdit],
    ),
  );
  const parts = withCurrent(offered.loading ? [] : offered.data, chosenPart);

  return (
    <RecordScreen titleKey={row === null ? "purch.new" : "purch.edit_title"} form={form} onLeave={onLeave} notice={<HistoryNotes />}>
      {(disabled) => (
        <>
          <ItemField id={fieldId("item")} items={items} value={item} onChange={(v) => { set("item", v); }} error={errorsOf("item")} disabled={disabled} />
          <SelectField id={fieldId("supplier")} label={t("field.supplier")} value={values.supplier} options={namedOptions(suppliers)} onChange={(v) => { set("supplier", v); }} error={errorsOf("supplier")} required disabled={disabled} />
          <SelectField
            id={fieldId("supplier_part")}
            label={t("field.supplier_part")}
            hint={t("hint.supplier_part")}
            value={values.supplier_part}
            options={parts.map((choice) => ({
              value: String(choice.id),
              label: `${choice.item_sku} \u00B7 ${choice.supplier_name} \u00B7 ${packText(t, language, choice.pack_size, choice.item_stock_unit, choice.pack_unit)}`,
            }))}
            onChange={(v) => {
              setChosenPart(chosen(parts, v));
              set("supplier_part", v);
            }}
            error={errorsOf("supplier_part")}
            disabled={disabled}
          />
          {offered.error === null ? null : <LoadFailedBanner error={offered.error} onRetry={offered.reload} />}
          <DateField id={fieldId("ordered_date")} label={t("field.ordered_date")} value={values.ordered_date} onChange={(v) => { set("ordered_date", v); }} error={errorsOf("ordered_date")} required disabled={disabled} />
          <DateField id={fieldId("received_date")} label={t("field.received_date")} hint={t("hint.received_date")} value={values.received_date} onChange={(v) => { set("received_date", v); }} error={errorsOf("received_date")} disabled={disabled} />
          <QuantityField
            id={fieldId("quantity")}
            label={t("field.quantity")}
            hint={t("hint.quantity", { decimals: QUANTITY_DECIMALS })}
            rule="positive"
            unit={chosen(items, item)?.stock_unit ?? null}
            value={values.quantity}
            onChange={(v) => { set("quantity", v); }}
            error={errorsOf("quantity")}
            disabled={disabled}
          />
          <TextField id={fieldId("unit_cost")} label={t("field.unit_cost")} hint={t("hint.unit_cost")} value={values.unit_cost} onChange={(v) => { set("unit_cost", v); }} error={errorsOf("unit_cost")} required inputMode="decimal" autoComplete="off" disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

// New purchases are refused on an inactive item or supplier, so those are not offered.
const loadChoices = (signal: AbortSignal): Promise<[Item[], Supplier[]]> => Promise.all([allItems({ is_active: true }, signal), allSuppliers({ is_active: true }, signal)]);

const getPurchase = async (id: number, signal?: AbortSignal): Promise<{ row: Purchase; part: SupplierPart | null }> => {
  const row = await purchases.get(id, signal);
  return { row, part: row.supplier_part === null ? null : await supplierParts.get(row.supplier_part, signal) };
};

export function NewPurchasePage(): React.JSX.Element {
  return (
    <NewRecord titleKey="purch.new" loadChoices={loadChoices}>
      {([items, suppliers]) => <PurchaseForm row={null} part={null} items={items} suppliers={suppliers} />}
    </NewRecord>
  );
}

export function PurchasePage(): React.JSX.Element {
  return (
    <ExistingRecord titleKey="purch.edit_title" get={getPurchase} loadChoices={loadChoices}>
      {({ row, part }, choices) => (
        <PurchaseForm
          row={row}
          part={part}
          items={withCurrent(choices?.[0] ?? null, itemOf(row))}
          suppliers={withCurrent<NamedChoice>(choices?.[1] ?? null, { id: row.supplier, name: row.supplier_name })}
        />
      )}
    </ExistingRecord>
  );
}
