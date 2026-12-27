// Decimal text from the API ("12.500") to words on screen. A value never becomes a JavaScript
// number on the way: Intl reads the text itself, and totals are integer arithmetic (flows.md
// "Quantities": values travel as strings, never through a floating-point sum).

import type { TFunction } from "i18next";

import type { CurrencyCode } from "../api/types";
import { intlLocale } from "./format";
import type { Language } from "./language";
import { unitWord } from "./units";

const DECIMAL = /^-?\d+(\.\d+)?$/;

/** "12.500" gives "12.5"; only zeros that say nothing are left out. */
export function plainDecimal(value: string): string {
  return value.includes(".") ? value.replace(/\.?0+$/, "") : value;
}

export function formatDecimal(value: string, language: Language, options: Intl.NumberFormatOptions = {}): string {
  if (!DECIMAL.test(value)) {
    throw new RangeError(`Not a decimal: ${value}`);
  }
  // Intl formats a numeric string exactly; the cast is for the ES2022 type library, which knows only numbers.
  return new Intl.NumberFormat(intlLocale(language), { maximumFractionDigits: 3, ...options }).format(value as unknown as number);
}

/** "12.5 kilograms", "1 bag", "0.5 bags": the word follows the number, and only exactly 1 is singular. */
export function quantityText(t: TFunction, language: Language, quantity: string, unit: string, options?: Intl.NumberFormatOptions): string {
  return `${formatDecimal(quantity, language, options)} ${unitWord(t, unit, quantity)}`;
}

/** "10 bags per box". */
export function packText(t: TFunction, language: Language, size: string, stockUnit: string, packUnit: string): string {
  return t("pack.label", { qty: formatDecimal(size, language), stockUnit: unitWord(t, stockUnit, size), packUnit: unitWord(t, packUnit, "1") });
}

/** The money sign alone ("$"): the code is always shown beside the amount, and says whose it is. */
function money(currency: CurrencyCode | null): Intl.NumberFormatOptions {
  return currency === null ? {} : { style: "currency", currency, currencyDisplay: "narrowSymbol" };
}

/** A cost or price with all the decimals it has (up to 4) and at least 2. */
export function amountText(value: string, language: Language, currency: CurrencyCode | null): string {
  return formatDecimal(value, language, { ...money(currency), minimumFractionDigits: 2, maximumFractionDigits: 4 });
}

/** quantity x unit cost, exact; rounded only for display. */
export function totalText(quantity: string, unitCost: string, language: Language, currency: CurrencyCode | null): string {
  return formatDecimal(multiply(quantity, unitCost), language, { ...money(currency), minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** "$" or "€", for the edge of an amount field. */
export function moneySign(currency: CurrencyCode, language: Language): string {
  const parts = new Intl.NumberFormat(intlLocale(language), money(currency)).formatToParts(0);
  return parts.find(({ type }) => type === "currency")?.value ?? currency;
}

export function multiply(a: string, b: string): string {
  if (!DECIMAL.test(a) || !DECIMAL.test(b)) {
    throw new RangeError(`Not decimals: ${a}, ${b}`);
  }
  const places = (text: string): number => (text.split(".")[1] ?? "").length;
  const scale = places(a) + places(b);
  const product = BigInt(a.replace(".", "")) * BigInt(b.replace(".", ""));
  const digits = (product < 0n ? -product : product).toString().padStart(scale + 1, "0");
  const text = scale === 0 ? digits : `${digits.slice(0, -scale)}.${digits.slice(-scale)}`;
  return product < 0n ? `-${text}` : text;
}
