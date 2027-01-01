// The numbers of an edit, before it is sent (flows.md "Editing a proposal before approval"). The
// server checks everything again. Quantities are whole thousandths and amounts whole cents, never
// floating point.

import type { ProposalLine } from "../api/types";
import { checkQuantity } from "../data/checks";
import type { FieldMessage } from "../data/recordForm";
import { multiply, plainDecimal } from "../i18n/decimals";

/** Why a quantity cannot be saved. `nearest`: the quantities that the supplier does accept. */
export type QuantityProblem = { nearest: readonly string[] } & (
  | { kind: "typed"; messages: readonly FieldMessage[] }
  | { kind: "minimum"; least: string }
  | { kind: "packs"; lower: string; upper: string }
  | { kind: "server"; text: string }
);

/** "12.5" with 3 places gives 12500n. The text has at most that many decimals. */
function units(text: string, places: number): bigint {
  const [whole = "", fraction = ""] = text.split(".");
  return BigInt(whole + fraction.padEnd(places, "0"));
}

function decimal(value: bigint, places: number): string {
  const digits = value.toString().padStart(places + 1, "0");
  return `${digits.slice(0, -places)}.${digits.slice(-places)}`;
}

const thousandths = (text: string): bigint => units(text, 3);
const quantity = (value: bigint): string => plainDecimal(decimal(value, 3));

/** Two valid quantities: "30" and "30.000" are the same. */
export function sameQuantity(a: string, b: string): boolean {
  return thousandths(a) === thousandths(b);
}

export function isQuantity(text: string): boolean {
  return checkQuantity(text, "positive") === undefined;
}

/** The supplier's minimum that the order was planned with. Null when the line has another supplier part since. */
export function minimumOf(line: ProposalLine): string | null {
  return line.supplier_part === line.plan.supplier_part ? line.plan.inputs.moq : null;
}

/** The rule of the API: whole packs, and at least the minimum. A quantity that did not change always passes. */
export function quantityProblem(line: ProposalLine, text: string): QuantityProblem | null {
  const messages = checkQuantity(text, "positive");
  if (messages !== undefined) {
    return { kind: "typed", messages, nearest: [] };
  }
  const minimum = minimumOf(line);
  if (sameQuantity(text, line.quantity) || minimum === null) {
    return null; // without the minimum the server judges
  }
  const asked = thousandths(text);
  const pack = thousandths(line.pack_size);
  const least = ((thousandths(minimum) + pack - 1n) / pack) * pack;
  const lower = (asked / pack) * pack;
  if (asked === lower && asked >= least) {
    return null;
  }
  if (lower < least) {
    return { kind: "minimum", least: quantity(least), nearest: [quantity(least)] };
  }
  const near = [quantity(lower), quantity(lower + pack)] as const;
  return { kind: "packs", lower: near[0], upper: near[1], nearest: near };
}

/** The total that the order gets: each line rounded to cents first, half up, as the API does. */
export function totalOf(lines: readonly { quantity: string; unitCost: string }[]): string {
  const cents = lines.reduce((sum, line) => {
    const [whole = "", fraction = ""] = multiply(line.quantity, line.unitCost).split(".");
    const padded = fraction.padEnd(3, "0");
    return sum + BigInt(whole + padded.slice(0, 2)) + (padded.charAt(2) >= "5" ? 1n : 0n);
  }, 0n);
  return decimal(cents, 2);
}
