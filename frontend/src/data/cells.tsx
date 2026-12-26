import type React from "react";
import { useTranslation } from "react-i18next";

import { quantityText } from "../i18n/decimals";
import { formatDate } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";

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

export function DateCell({ value }: { value: string | null }): React.JSX.Element {
  const { language } = useLanguage();
  return <>{value === null ? NOTHING : formatDate(value, language)}</>;
}
