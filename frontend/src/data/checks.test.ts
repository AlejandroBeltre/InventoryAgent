import { describe, expect, test } from "vitest";

import { changedOnly, checkCost, checkDays, checkQuantity, type QuantityRule } from "./checks";

const key = (found: ReturnType<typeof checkQuantity>): string | undefined => {
  const first = found?.[0];
  return first !== undefined && "key" in first ? first.key : undefined;
};

describe("checkQuantity", () => {
  test.each<[string, QuantityRule, string | undefined]>([
    ["", "positive", "val.required"],
    ["12,5", "positive", "val.decimal_format"],
    ["1 000", "positive", "val.decimal_format"],
    ["1e3", "positive", "val.decimal_format"],
    ["+5", "change", "val.decimal_format"],
    [".5", "positive", "val.decimal_format"],
    ["2.1255", "positive", "val.max_decimals"],
    ["2.1250", "positive", "val.max_decimals"],
    ["100000000000", "positive", "val.max_quantity"],
    ["99999999999.999", "positive", undefined],
    ["000000000000012.5", "positive", undefined],
    ["0", "positive", "val.positive_number"],
    ["0.000", "positive", "val.positive_number"],
    ["-1", "positive", "val.positive_number"],
    ["0.001", "positive", undefined],
    ["0", "count", undefined],
    ["-0.5", "count", "val.stock_negative"],
    ["-0.5", "change", undefined],
    ["-0.00", "change", "val.delta_zero"],
  ])("%j as %s: %s", (text, rule, expected) => {
    expect(key(checkQuantity(text, rule))).toBe(expected);
  });
});

test("costs take up to 4 decimals and zero; days are whole", () => {
  expect(checkCost("0")).toBeUndefined();
  expect(checkCost("0.0001")).toBeUndefined();
  expect(key(checkCost("0.00001"))).toBe("val.max_decimals");
  expect(key(checkCost("-1"))).toBe("val.min_number");
  expect(key(checkCost("abc"))).toBe("val.number");
  expect(checkDays("0")).toBeUndefined();
  expect(key(checkDays("1.5"))).toBe("val.integer");
  expect(key(checkDays("-1"))).toBe("val.min_integer");
});

test("a patch carries only what changed", () => {
  expect(changedOnly({ a: 1, b: null, c: "x" }, { a: 1, b: 2, c: "x" })).toEqual({ b: null });
});
