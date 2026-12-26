import { describe, expect, test } from "vitest";

import { itemPatchBody, NEW_ITEM, validateItem, type ItemValues } from "./itemValues";
import { plainDecimal } from "../i18n/decimals";

const VALID: ItemValues = { ...NEW_ITEM, sku: "A", name: "B", stock_unit: "bag" };

describe("item rules", () => {
  test.each<[string, ItemValues["net_content_unit"], object]>([
    ["", "", {}],
    ["5", "lb", {}],
    ["0.001", "lb", {}],
    ["5", "", { net_content_unit: [{ key: "val.net_content_both" }] }],
    ["", "lb", { net_content_quantity: [{ key: "val.net_content_both" }] }],
    ["0", "lb", { net_content_quantity: [{ key: "val.positive_number" }] }],
    ["0.000", "lb", { net_content_quantity: [{ key: "val.positive_number" }] }],
    ["-0.01", "lb", { net_content_quantity: [{ key: "val.positive_number" }] }],
    ["5 ", "lb", { net_content_quantity: [{ key: "val.number" }] }],
    ["1,5", "lb", { net_content_quantity: [{ key: "val.number" }] }],
    ["1e3", "lb", { net_content_quantity: [{ key: "val.number" }] }],
  ])("net content %j %j", (net_content_quantity, net_content_unit, expected) => {
    expect(validateItem({ ...VALID, net_content_quantity, net_content_unit })).toEqual(expected);
  });

  test("lengths: 100 and 200 characters pass, one more does not; an emoji counts as one", () => {
    expect(validateItem({ ...VALID, sku: "x".repeat(100), name: "\u{1F35A}".repeat(200) })).toEqual({});
    expect(Object.keys(validateItem({ ...VALID, sku: "x".repeat(101), name: "x".repeat(201) }))).toEqual(["sku", "name"]);
  });

  test("clearing net content sends both as null; one changed half sends the pair", () => {
    const initial: ItemValues = { ...VALID, net_content_quantity: "5", net_content_unit: "lb" };
    expect(itemPatchBody({ ...initial, net_content_quantity: "", net_content_unit: "" }, initial)).toEqual({ net_content_quantity: null, net_content_unit: null });
    expect(itemPatchBody({ ...initial, net_content_quantity: "6" }, initial)).toEqual({ net_content_quantity: "6", net_content_unit: "lb" });
    expect(itemPatchBody(initial, initial)).toEqual({});
  });

  test.each([["5.000", "5"], ["0.500", "0.5"], ["100", "100"], ["100.000", "100"], ["1.234", "1.234"]])("%s is edited as %s", (from, to) => {
    expect(plainDecimal(from)).toBe(to);
  });
});
