import { describe, expect, test } from "vitest";

import { formatDate, formatMoney, formatNumber, intlLocale } from "./format";
import { detectInitialLanguage, fromNavigator, rememberLanguage, savedLanguageForUser } from "./language";

describe("Intl helpers", () => {
  test("locales: en-US and es-419", () => {
    expect(intlLocale("en")).toBe("en-US");
    expect(intlLocale("es")).toBe("es-419");
  });

  test("numbers and money follow the language", () => {
    expect(formatNumber(1234567.891, "en")).toBe("1,234,567.891");
    expect(formatNumber(1234567.891, "es")).toMatch(/^1[,.\s\u00A0\u202F]234[,.\s\u00A0\u202F]567[.,]891$/);
    expect(formatMoney(1234.5, "DOP", "en")).toContain("1,234.50");
    expect(formatMoney(1234.5, "DOP", "es")).toContain("234");
  });

  test("an ISO date never shifts a day and differs by language", () => {
    expect(formatDate("2026-12-20", "en")).toBe("Dec 20, 2026");
    expect(formatDate("2026-12-20", "es")).toMatch(/20/);
    expect(formatDate("2026-12-20", "es")).not.toBe(formatDate("2026-12-20", "en"));
    expect(() => formatDate("20/12/2026", "en")).toThrow(RangeError);
  });
});

describe("language choice", () => {
  test("navigator language, then Spanish by default", () => {
    expect(fromNavigator(["en-GB", "es"])).toBe("en");
    expect(fromNavigator(["fr-FR", "es-DO"])).toBe("es");
    expect(fromNavigator(["fr-FR"])).toBeNull();
    expect(detectInitialLanguage()).toMatch(/^(en|es)$/);
  });

  test("a device choice beats the browser; a per-user choice is separate", () => {
    rememberLanguage("en", null);
    expect(detectInitialLanguage()).toBe("en");
    expect(savedLanguageForUser(9)).toBeNull();
    rememberLanguage("es", 9);
    expect(savedLanguageForUser(9)).toBe("es");
    expect(savedLanguageForUser(10)).toBeNull();
  });
});
