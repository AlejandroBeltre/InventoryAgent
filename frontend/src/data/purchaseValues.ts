import type { Purchase, PurchaseCreate, SupplierPart } from "../api/types";
import { plainDecimal } from "../i18n/decimals";
import { checkChosen, checkCost, checkQuantity, problems } from "./checks";
import type { FieldErrors } from "./recordForm";

export interface PurchaseValues {
  item: string;
  supplier: string;
  supplier_part: string;
  ordered_date: string;
  received_date: string;
  quantity: string;
  unit_cost: string;
}

export const NEW_PURCHASE: PurchaseValues = { item: "", supplier: "", supplier_part: "", ordered_date: "", received_date: "", quantity: "", unit_cost: "" };

export function purchaseValues(row: Purchase): PurchaseValues {
  return {
    item: String(row.item),
    supplier: String(row.supplier),
    supplier_part: row.supplier_part === null ? "" : String(row.supplier_part),
    ordered_date: row.ordered_date,
    received_date: row.received_date ?? "",
    quantity: plainDecimal(row.quantity),
    unit_cost: plainDecimal(row.unit_cost),
  };
}

/** `part` is the chosen supplier part: it must be this supplier's, for this item. */
export function validatePurchase(values: PurchaseValues, part: Pick<SupplierPart, "item" | "supplier"> | null): FieldErrors<keyof PurchaseValues> {
  const mismatch = part !== null && (String(part.item) !== values.item || String(part.supplier) !== values.supplier);
  // ISO dates of the same length compare as text.
  const early = values.received_date !== "" && values.ordered_date !== "" && values.received_date < values.ordered_date;
  return problems<keyof PurchaseValues>({
    item: checkChosen(values.item),
    supplier: checkChosen(values.supplier),
    supplier_part: mismatch ? [{ key: "val.part_mismatch" }] : undefined,
    ordered_date: checkChosen(values.ordered_date),
    received_date: early ? [{ key: "val.received_before_ordered" }] : undefined,
    quantity: checkQuantity(values.quantity, "positive"),
    unit_cost: checkCost(values.unit_cost),
  });
}

export function purchaseBody(values: PurchaseValues): Omit<PurchaseCreate, "location" | "use_default_location"> {
  return {
    item: Number(values.item),
    supplier: Number(values.supplier),
    supplier_part: values.supplier_part === "" ? null : Number(values.supplier_part),
    ordered_date: values.ordered_date,
    received_date: values.received_date === "" ? null : values.received_date,
    quantity: values.quantity, // strings: decimals never pass through a float
    unit_cost: values.unit_cost,
  };
}
