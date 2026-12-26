// Checks a form makes before sending (flows.md "Quantities" and "Forms"). The text is judged as
// typed and never corrected: what passes is sent as it stands, and the server decides again.

import type { FieldMessage } from "./recordForm";

export const QUANTITY_DECIMALS = 3;
export const COST_DECIMALS = 4;
/** backend/catalog/quantities.py QUANTITY_MAX. */
export const QUANTITY_MAX = "99999999999.999";
const QUANTITY_WHOLE_DIGITS = 11;

const DECIMAL = /^-?\d+(\.\d+)?$/;
const isZero = (text: string): boolean => !/[1-9]/.test(text);
const decimals = (text: string): number => (text.split(".")[1] ?? "").length;

/** positive: more than 0. count: 0 or more. change: any sign, never 0. */
export type QuantityRule = "positive" | "count" | "change";

export function checkQuantity(text: string, rule: QuantityRule): FieldMessage[] | undefined {
  if (text === "") {
    return [{ key: "val.required" }];
  }
  if (!DECIMAL.test(text)) {
    return [{ key: "val.decimal_format" }];
  }
  if (decimals(text) > QUANTITY_DECIMALS) {
    return [{ key: "val.max_decimals", values: { max: QUANTITY_DECIMALS } }];
  }
  const whole = (text.replace("-", "").split(".")[0] ?? "").replace(/^0+/, "");
  if (whole.length > QUANTITY_WHOLE_DIGITS) {
    return [{ key: "val.max_quantity", values: { max: { decimal: QUANTITY_MAX } } }];
  }
  if (rule === "change") {
    return isZero(text) ? [{ key: "val.delta_zero" }] : undefined;
  }
  if (rule === "count") {
    return text.startsWith("-") ? [{ key: "val.stock_negative" }] : undefined;
  }
  return text.startsWith("-") || isZero(text) ? [{ key: "val.positive_number" }] : undefined;
}

/** Unit cost or price: 0 or more, up to 4 decimals. */
export function checkCost(text: string): FieldMessage[] | undefined {
  if (!DECIMAL.test(text)) {
    return [{ key: text === "" ? "val.required" : "val.number" }];
  }
  if (text.startsWith("-")) {
    return [{ key: "val.min_number", values: { min: 0 } }];
  }
  return decimals(text) > COST_DECIMALS ? [{ key: "val.max_decimals", values: { max: COST_DECIMALS } }] : undefined;
}

/** Whole days, 0 or more. */
export function checkDays(text: string): FieldMessage[] | undefined {
  if (!/^-?\d+$/.test(text)) {
    return [{ key: text === "" ? "val.required" : "val.integer" }];
  }
  return text.startsWith("-") ? [{ key: "val.min_integer", values: { min: 0 } }] : undefined;
}

export function checkChosen(value: string): FieldMessage[] | undefined {
  return value === "" ? [{ key: "val.required" }] : undefined;
}

/** Only the fields that have a problem. */
export function problems<Name extends string>(found: Partial<Record<Name, FieldMessage[] | undefined>>): Partial<Record<Name, FieldMessage[]>> {
  return Object.fromEntries(Object.entries(found).filter(([, messages]) => messages !== undefined)) as Partial<Record<Name, FieldMessage[]>>;
}

/** What a PATCH sends: only the members of the body that the user changed. */
export function changedOnly<Body extends object>(body: Body, before: Body): Partial<Body> {
  return Object.fromEntries(Object.entries(body).filter(([name, value]) => value !== before[name as keyof Body])) as Partial<Body>;
}
