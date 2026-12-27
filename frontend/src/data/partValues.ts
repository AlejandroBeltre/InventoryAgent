import type { PackUnitCode, SupplierPart, SupplierPartCreate, SupplierPartPatch } from "../api/types";
import { plainDecimal } from "../i18n/decimals";
import { changedOnly, checkChosen, checkCost, checkDays, checkQuantity, problems } from "./checks";
import type { FieldErrors } from "./recordForm";

/** What the supplier part form holds: text as typed, ids as the selects give them. */
export interface PartValues {
  supplier: string;
  item: string;
  moq: string;
  pack_size: string;
  pack_unit: PackUnitCode | "";
  lead_time_days: string;
  unit_cost: string;
  is_active: boolean;
}

export function newPart(item: string): PartValues {
  return { supplier: "", item, moq: "1", pack_size: "1", pack_unit: "", lead_time_days: "", unit_cost: "", is_active: true };
}

export function partValues(part: SupplierPart): PartValues {
  return {
    supplier: String(part.supplier),
    item: String(part.item),
    moq: plainDecimal(part.moq),
    pack_size: plainDecimal(part.pack_size),
    pack_unit: part.pack_unit,
    lead_time_days: String(part.lead_time_days),
    unit_cost: plainDecimal(part.unit_cost),
    is_active: part.is_active,
  };
}

export function validatePart(values: PartValues): FieldErrors<keyof PartValues> {
  return problems<keyof PartValues>({
    supplier: checkChosen(values.supplier),
    item: checkChosen(values.item),
    moq: checkQuantity(values.moq, "positive"),
    pack_size: checkQuantity(values.pack_size, "positive"),
    pack_unit: checkChosen(values.pack_unit),
    lead_time_days: checkDays(values.lead_time_days),
    unit_cost: checkCost(values.unit_cost),
  });
}

export function partCreateBody(values: PartValues): SupplierPartCreate {
  if (values.pack_unit === "") {
    throw new Error("validatePart must pass before a supplier part is sent");
  }
  return {
    supplier: Number(values.supplier),
    item: Number(values.item),
    moq: values.moq, // strings: decimals never pass through a float
    pack_size: values.pack_size,
    pack_unit: values.pack_unit,
    lead_time_days: Number(values.lead_time_days),
    unit_cost: values.unit_cost,
    is_active: values.is_active,
  };
}

/** Only what the user changed; the supplier and the item of a part never change. */
export function partPatchBody(values: PartValues, initial: PartValues): SupplierPartPatch {
  return changedOnly(partCreateBody(values), partCreateBody(initial));
}
