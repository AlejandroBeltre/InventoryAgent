import { describe, expect, test } from "vitest";

import { createI18n } from ".";
import { amountText, formatDecimal, moneySign, multiply, plainDecimal, quantityText, totalText } from "./decimals";

describe("decimal text", () => {
  test("only zeros that say nothing are left out", () => {
    expect(["12.500", "200.000", "200", "0.000", "0.001"].map(plainDecimal)).toEqual(["12.5", "200", "200", "0", "0.001"]);
  });

  test("the largest quantity keeps every digit", () => {
    expect(formatDecimal("99999999999.999", "en")).toBe("99,999,999,999.999");
    expect(() => formatDecimal("1e3", "en")).toThrow(RangeError);
  });

  test("the unit follows the number: only exactly 1 is singular", async () => {
    const { t } = await createI18n("en");
    expect(["1.000", "0.500", "12.500", "0.000", "-1.000"].map((value) => quantityText(t, "en", value, "bag"))).toEqual(["1 bag", "0.5 bags", "12.5 bags", "0 bags", "-1 bag"]);
    const spanish = await createI18n("es");
    expect(quantityText(spanish.t, "es", "12.500", "kg")).toBe("12.5 kilogramos");
  });

  test("costs keep their decimals, at least two", () => {
    expect(["150.0000", "0.1234", "2.5000"].map((value) => amountText(value, "en", null))).toEqual(["150.00", "0.1234", "2.50"]);
  });

  test("totals are exact and rounded only for display", () => {
    expect(multiply("3.000", "0.1000")).toBe("0.3000000");
    expect(multiply("-2.5", "3")).toBe("-7.5");
    expect(multiply("99999999999.999", "99999999.9999")).toBe(multiplyByHand());
    expect(totalText("3.000", "0.3350", "en", null)).toBe("1.01"); // 1.005, which a float holds as 1.00499…
  });
});

test.each<["en" | "es", "DOP" | "USD" | "EUR", string]>([
  ["en", "DOP", "$1,234.5678"],
  ["en", "USD", "$1,234.5678"],
  ["en", "EUR", "€1,234.5678"],
  ["es", "DOP", "$1,234.5678"],
  ["es", "USD", "$1,234.5678"],
  ["es", "EUR", "€1,234.5678"],
])("in %s, %s shows its money sign and every decimal", (language, currency, text) => {
  expect(amountText("1234.5678", language, currency)).toBe(text);
  expect(moneySign(currency, language)).toBe(text.charAt(0));
});

/** 99999999999.999 x 99999999.9999 with integers. */
function multiplyByHand(): string {
  const digits = (99999999999999n * 999999999999n).toString();
  return `${digits.slice(0, -7)}.${digits.slice(-7)}`;
}
