import type React from "react";
import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router";

import { createItem, getItem, listUnits, updateItem } from "../api/catalog";
import type { Item, Unit } from "../api/types";
import { CheckboxField, SelectField, TextField } from "../components/Field";
import { ALL_KINDS, NET_CONTENT_KINDS, unitGroups } from "../i18n/units";
import { NotFoundState } from "../shell/States";
import { ItemParts } from "./ItemParts";
import { itemCreateBody, itemPatchBody, itemValues, NEW_ITEM, validateItem, type ItemValues } from "./itemValues";
import { useRecordForm } from "./recordForm";
import { CreateOnly, parseRecordId, RecordLoader, RecordScreen, useSaved } from "./RecordScreen";
import { useLoad } from "./useLoad";

const PATH = "/items";
const NET_CONTENT = ["net_content_quantity", "net_content_unit"] as const;

function ItemForm({ item, units }: { item: Item | null; units: Unit[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { onSaved, onLeave } = useSaved(PATH);
  const form = useRecordForm<ItemValues>({
    initial: item === null ? NEW_ITEM : itemValues(item),
    labels: {
      sku: "field.sku",
      name: "field.name",
      stock_unit: "field.stock_unit",
      net_content_quantity: "field.net_content_quantity",
      net_content_unit: "field.net_content_unit",
      is_active: "field.is_active",
    },
    linked: NET_CONTENT,
    validate: validateItem,
    save: (values, initial) => (item === null ? createItem(itemCreateBody(values)) : updateItem(item.id, itemPatchBody(values, initial))),
    onSaved,
  });
  const { values, set, errorsOf, fieldId } = form;

  return (
    <RecordScreen titleKey={item === null ? "items.new_title" : "items.edit_title"} form={form} onLeave={onLeave} section={item === null ? null : <ItemParts item={item} units={units} />}>
      {(disabled) => (
        <>
          <TextField id={fieldId("sku")} label={t("field.sku")} value={values.sku} onChange={(v) => { set("sku", v); }} error={errorsOf("sku")} required autoComplete="off" disabled={disabled} />
          <TextField id={fieldId("name")} label={t("field.name")} value={values.name} onChange={(v) => { set("name", v); }} error={errorsOf("name")} required autoComplete="off" disabled={disabled} />
          <SelectField
            id={fieldId("stock_unit")}
            label={t("field.stock_unit")}
            hint={t("hint.stock_unit")}
            value={values.stock_unit}
            groups={unitGroups(t, units, ALL_KINDS)}
            onChange={(v) => { set("stock_unit", v as ItemValues["stock_unit"]); }}
            error={errorsOf("stock_unit")}
            required
            disabled={disabled}
          />
          <TextField
            id={fieldId("net_content_quantity")}
            label={t("field.net_content_quantity")}
            hint={t("hint.net_content")}
            value={values.net_content_quantity}
            onChange={(v) => { set("net_content_quantity", v); }}
            error={errorsOf("net_content_quantity")}
            inputMode="decimal"
            autoComplete="off"
            disabled={disabled}
          />
          <SelectField
            id={fieldId("net_content_unit")}
            label={t("field.net_content_unit")}
            value={values.net_content_unit}
            groups={unitGroups(t, units, NET_CONTENT_KINDS)}
            onChange={(v) => { set("net_content_unit", v as ItemValues["net_content_unit"]); }}
            error={errorsOf("net_content_unit")}
            disabled={disabled}
          />
          <CheckboxField id={fieldId("is_active")} label={t("field.is_active")} checked={values.is_active} onChange={(v) => { set("is_active", v); }} error={errorsOf("is_active")} disabled={disabled} />
        </>
      )}
    </RecordScreen>
  );
}

export function NewItemPage(): React.JSX.Element {
  const loaded = useLoad(useCallback((signal: AbortSignal) => listUnits(signal), []));
  return (
    <CreateOnly>
      <RecordLoader loaded={loaded} titleKey="items.new_title">
        {(units) => <ItemForm item={null} units={units} />}
      </RecordLoader>
    </CreateOnly>
  );
}

function ExistingItem({ id }: { id: number }): React.JSX.Element {
  const loaded = useLoad(useCallback((signal: AbortSignal) => Promise.all([getItem(id, signal), listUnits(signal)]), [id]));
  return (
    <RecordLoader loaded={loaded} titleKey="items.edit_title">
      {([item, units]) => <ItemForm item={item} units={units} />}
    </RecordLoader>
  );
}

export function ItemPage(): React.JSX.Element {
  const id = parseRecordId(useParams()["id"]);
  return id === null ? <NotFoundState /> : <ExistingItem key={id} id={id} />;
}
