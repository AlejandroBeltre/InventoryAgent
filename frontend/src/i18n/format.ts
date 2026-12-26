// Locale-aware numbers, money and dates (FR-G5). Strings never contain formatted values; they
// take them as placeholders. Spanish uses es-419 (decision Q9), English en-US.
// Dates travel as ISO YYYY-MM-DD and are shown with Intl in UTC so a date never shifts a day.

import type { Language } from "./language";

export function intlLocale(language: Language): string {
  return language === "es" ? "es-419" : "en-US";
}

export function formatNumber(value: number, language: Language, options?: Intl.NumberFormatOptions): string {
  return new Intl.NumberFormat(intlLocale(language), options).format(value);
}

/** `currency` is an ISO 4217 code from the tenant settings (api-needs N2; not available yet). */
export function formatMoney(value: number, currency: string, language: Language): string {
  return formatNumber(value, language, { style: "currency", currency });
}

/** A moment (ISO 8601 with an offset), shown in the reader's own time zone. */
export function formatDateTime(iso: string, language: Language): string {
  return new Intl.DateTimeFormat(intlLocale(language), { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
}

export function formatDate(iso: string, language: Language): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (match === null) {
    throw new RangeError(`Not an ISO date (YYYY-MM-DD): ${iso}`);
  }
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return new Intl.DateTimeFormat(intlLocale(language), { dateStyle: "medium", timeZone: "UTC" }).format(date);
}

/** A moment from the API (ISO with a time zone), shown in the reader's own time zone. */
export function formatDateTime(iso: string, language: Language): string {
  return new Intl.DateTimeFormat(intlLocale(language), { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));
}

const KILOBYTE = 1024;
const MEGABYTE = KILOBYTE * 1024;

/** "184 kB", "9.4 MB". A file is never shown as 0 kB. */
export function formatFileSize(bytes: number, language: Language): string {
  return bytes >= MEGABYTE
    ? formatNumber(bytes / MEGABYTE, language, { style: "unit", unit: "megabyte", maximumFractionDigits: 1 })
    : formatNumber(Math.ceil(bytes / KILOBYTE), language, { style: "unit", unit: "kilobyte" });
}
