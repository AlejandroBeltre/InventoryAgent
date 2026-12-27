import type React from "react";

import { TextField, type FieldProps } from "../components/Field";
import { moneySign } from "../i18n/decimals";
import { useLanguage } from "../i18n/useLanguage";
import { useCurrency } from "./useCurrency";

type AmountFieldProps = Pick<FieldProps, "id" | "label" | "value" | "onChange" | "error" | "hint" | "required" | "disabled">;

/** A cost or price, between the money sign and the name of its currency. */
export function AmountField(props: AmountFieldProps): React.JSX.Element {
  const { language } = useLanguage();
  const currency = useCurrency();
  return (
    <TextField
      {...props}
      inputMode="decimal"
      autoComplete="off"
      affix={currency === null ? undefined : { before: moneySign(currency, language), after: currency }}
    />
  );
}
