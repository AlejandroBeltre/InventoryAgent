import type React from "react";
import { useTranslation } from "react-i18next";

import type { CurrencyCode } from "../api/types";
import { amountText, quantityText, totalText } from "../i18n/decimals";
import { formatDate } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { useCurrency } from "./useCurrency";

export const NOTHING = "\u2014";

export function ItemCell({ sku, name }: { sku: string; name: string }): React.JSX.Element {
  return (
    <>
      <span className="mono sku">{sku}</span> {name}
    </>
  );
}

export function QuantityCell({ value, unit, signed = false }: { value: string; unit: string; signed?: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  return <>{quantityText(t, language, value, unit, signed ? { signDisplay: "exceptZero" } : undefined)}</>;
}

/** "$152.50 DOP": the money sign, and the currency in small text beside it (owner decision Q8). */
export function Money({ text, currency }: { text: string; currency: CurrencyCode | null }): React.JSX.Element {
  return (
    <span className="money">
      {text}
      {currency === null ? null : (
        <>
          {" "}
          <small>{currency}</small>
        </>
      )}
    </span>
  );
}

export function AmountCell({ value }: { value: string }): React.JSX.Element {
  const { language } = useLanguage();
  const currency = useCurrency();
  return <Money text={amountText(value, language, currency)} currency={currency} />;
}

export function TotalCell({ quantity, unitCost }: { quantity: string; unitCost: string }): React.JSX.Element {
  const { language } = useLanguage();
  const currency = useCurrency();
  return <Money text={totalText(quantity, unitCost, language, currency)} currency={currency} />;
}

export function DateCell({ value }: { value: string | null }): React.JSX.Element {
  const { language } = useLanguage();
  return <span className="nowrap">{value === null ? NOTHING : formatDate(value, language)}</span>;
}
