import type React from "react";
import { useTranslation } from "react-i18next";

import { supplierParts } from "../api/catalog";
import type { SupplierPart, Unit } from "../api/types";
import { CheckboxField, SelectField, TextField } from "../components/Field";
import { packText } from "../i18n/decimals";
import { PACK_KINDS, unitGroups } from "../i18n/units";
import { useLanguage } from "../i18n/useLanguage";
import { AmountField } from "./AmountField";
import { checkQuantity, QUANTITY_DECIMALS } from "./checks";
import { chosen, itemOptions, namedOptions, type ItemChoice, type NamedChoice } from "./choices";
import { newPart, partCreateBody, partPatchBody, partValues, validatePart, type PartValues } from "./partValues";
import { QuantityField } from "./QuantityField";
import { useRecordForm, type RecordForm } from "./recordForm";

interface PartFormOptions {
  part: SupplierPart | null;
  /** The item of a new part, when it is already known. */
  item?: ItemChoice;
  idPrefix?: string;
  onSaved: () => void;
}

export function usePartForm({ part, item, idPrefix, onSaved }: PartFormOptions): RecordForm<PartValues> {
  return useRecordForm<PartValues>({
    initial: part === null ? newPart(item === undefined ? "" : String(item.id)) : partValues(part),
    labels: {
      supplier: "field.supplier",
      item: "field.item",
      moq: "field.moq",
      pack_size: "field.units_per_pack",
      pack_unit: "field.pack_unit",
      lead_time_days: "field.lead_time",
      unit_cost: "field.unit_cost",
      is_active: "field.is_active",
    },
    validate: validatePart,
    save: (values, initial) => (part === null ? supplierParts.create(partCreateBody(values)) : supplierParts.update(part.id, partPatchBody(values, initial))),
    uniqueField: item === undefined ? "item" : "supplier",
    idPrefix,
    onSaved,
  });
}

interface PartFieldsProps {
  form: RecordForm<PartValues>;
  items: ItemChoice[];
  suppliers: NamedChoice[];
  units: Unit[];
  disabled: boolean;
  /** The supplier and the item of a saved part never change (the API refuses it). */
  supplierFixed: boolean;
  itemFixed: boolean;
}

export function PartFields({ form, items, suppliers, units, disabled, supplierFixed, itemFixed }: PartFieldsProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { values, set, errorsOf, fieldId } = form;
  const unit = chosen(items, values.item)?.stock_unit ?? null;
  const decimals = { decimals: QUANTITY_DECIMALS };
  const pack =
    unit === null || values.pack_unit === "" || checkQuantity(values.pack_size, "positive") !== undefined
      ? t("pack.preview_empty")
      : packText(t, language, values.pack_size, unit, values.pack_unit);

  return (
    <>
      <SelectField id={fieldId("supplier")} label={t("field.supplier")} value={values.supplier} options={namedOptions(suppliers)} onChange={(v) => { set("supplier", v); }} error={errorsOf("supplier")} required disabled={disabled || supplierFixed} />
      <SelectField id={fieldId("item")} label={t("field.item")} value={values.item} options={itemOptions(t, items)} onChange={(v) => { set("item", v); }} error={errorsOf("item")} required disabled={disabled || itemFixed} />
      <QuantityField id={fieldId("moq")} label={t("field.moq")} hint={t("hint.moq", decimals)} rule="positive" unit={unit} value={values.moq} onChange={(v) => { set("moq", v); }} error={errorsOf("moq")} disabled={disabled} />
      <TextField
        id={fieldId("pack_size")}
        label={t("field.units_per_pack")}
        hint={t("hint.units_per_pack", decimals)}
        value={values.pack_size}
        onChange={(v) => { set("pack_size", v); }}
        error={errorsOf("pack_size")}
        required
        inputMode="decimal"
        autoComplete="off"
        disabled={disabled}
      />
      <SelectField
        id={fieldId("pack_unit")}
        label={t("field.pack_unit")}
        hint={t("hint.pack_unit")}
        value={values.pack_unit}
        groups={unitGroups(t, units, PACK_KINDS)}
        onChange={(v) => { set("pack_unit", v as PartValues["pack_unit"]); }}
        error={errorsOf("pack_unit")}
        required
        disabled={disabled}
      />
      <TextField id={fieldId("lead_time_days")} label={t("field.lead_time")} hint={t("hint.lead_time")} value={values.lead_time_days} onChange={(v) => { set("lead_time_days", v); }} error={errorsOf("lead_time_days")} required inputMode="numeric" autoComplete="off" disabled={disabled} />
      <AmountField id={fieldId("unit_cost")} label={t("field.unit_cost")} hint={t("hint.unit_cost")} value={values.unit_cost} onChange={(v) => { set("unit_cost", v); }} error={errorsOf("unit_cost")} required disabled={disabled} />
      <CheckboxField id={fieldId("is_active")} label={t("field.is_active")} checked={values.is_active} onChange={(v) => { set("is_active", v); }} error={errorsOf("is_active")} disabled={disabled} />
      <p className="banner banner-info" aria-live="polite">
        {pack}
      </p>
    </>
  );
}
