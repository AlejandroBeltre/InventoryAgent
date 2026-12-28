import type { TFunction } from "i18next";

import { formatDecimal } from "../i18n/decimals";
import type { Language } from "../i18n/language";
import { unitWord } from "../i18n/units";

/**
 * An expected quantity with one decimal, or two figures below 1. The model gives three decimals,
 * which would read as a precision no forecast has. Recorded quantities are never rounded.
 */
export function expected(value: string, language: Language): string {
  const small = Math.abs(Number(value)) < 1;
  return formatDecimal(value, language, small ? { maximumSignificantDigits: 2 } : { maximumFractionDigits: 1 });
}

export function expectedQuantity(t: TFunction, language: Language, value: string, unit: string): string {
  const shown = expected(value, language);
  return `${shown} ${unitWord(t, unit, shown === "1" ? "1" : "2")}`;
}
