import type React from "react";
import { useTranslation } from "react-i18next";

import { TextField, type FieldProps } from "../components/Field";
import { quantityText } from "../i18n/decimals";
import { useLanguage } from "../i18n/useLanguage";
import { checkQuantity, type QuantityRule } from "./checks";

interface QuantityFieldProps extends Pick<FieldProps, "id" | "label" | "value" | "onChange" | "error" | "hint" | "disabled"> {
  rule: QuantityRule;
  /** Stock unit of the chosen item; null while there is none. */
  unit: string | null;
}

/** A decimal quantity with the line that reads it back once it is valid (flows.md "Quantities"). */
export function QuantityField({ rule, unit, ...field }: QuantityFieldProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const readable = unit !== null && field.disabled !== true && checkQuantity(field.value, rule) === undefined;
  return (
    <TextField
      {...field}
      required
      inputMode="decimal"
      autoComplete="off"
      reads={readable ? t("hint.quantity_reads_as", { quantity: quantityText(t, language, field.value, unit) }) : ""}
    />
  );
}
