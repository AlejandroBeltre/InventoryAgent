import type { Item, ItemCreate, ItemPatch, NetContentUnitCode, StockUnitCode } from "../api/types";
import { checkText, type FieldErrors } from "./recordForm";

/** What the item form holds: text as typed, "" for an empty select. */
export interface ItemValues {
  sku: string;
  name: string;
  stock_unit: StockUnitCode | "";
  net_content_quantity: string;
  net_content_unit: NetContentUnitCode | "";
  is_active: boolean;
}

export const NEW_ITEM: ItemValues = { sku: "", name: "", stock_unit: "", net_content_quantity: "", net_content_unit: "", is_active: true };

/** "5.000" from the API is edited as "5"; only zeros that say nothing are left out. */
export function plainDecimal(value: string): string {
  return value.includes(".") ? value.replace(/\.?0+$/, "") : value;
}

export function itemValues(item: Item): ItemValues {
  return {
    sku: item.sku,
    name: item.name,
    stock_unit: item.stock_unit,
    net_content_quantity: item.net_content_quantity === null ? "" : plainDecimal(item.net_content_quantity),
    net_content_unit: item.net_content_unit ?? "",
    is_active: item.is_active,
  };
}

export function validateItem(values: ItemValues): FieldErrors<keyof ItemValues> {
  const errors: FieldErrors<keyof ItemValues> = {};
  const sku = checkText(values.sku, 100);
  const name = checkText(values.name, 200);
  if (sku !== undefined) errors.sku = sku;
  if (name !== undefined) errors.name = name;
  if (values.stock_unit === "") errors.stock_unit = [{ key: "val.required" }];

  const quantity = values.net_content_quantity.trim();
  if (quantity === "") {
    if (values.net_content_unit !== "") errors.net_content_quantity = [{ key: "val.net_content_both" }];
  } else if (!/^-?\d+(\.\d+)?$/.test(quantity)) {
    errors.net_content_quantity = [{ key: "val.number" }];
  } else if (quantity.startsWith("-") || !/[1-9]/.test(quantity)) {
    errors.net_content_quantity = [{ key: "val.positive_number" }];
  }
  if (quantity !== "" && values.net_content_unit === "") errors.net_content_unit = [{ key: "val.net_content_both" }];
  return errors;
}

function netContent(values: ItemValues): Pick<ItemCreate, "net_content_quantity" | "net_content_unit"> {
  const quantity = values.net_content_quantity.trim();
  return {
    net_content_quantity: quantity === "" ? null : quantity, // a string: decimals never pass through a float
    net_content_unit: values.net_content_unit === "" ? null : values.net_content_unit,
  };
}

export function itemCreateBody(values: ItemValues): ItemCreate {
  if (values.stock_unit === "") {
    throw new Error("validateItem must pass before an item is sent");
  }
  return { sku: values.sku, name: values.name, stock_unit: values.stock_unit, ...netContent(values), is_active: values.is_active };
}

/** Only what the user changed. Net content travels as a pair because the server judges it as one. */
export function itemPatchBody(values: ItemValues, initial: ItemValues): ItemPatch {
  const body: ItemPatch = {};
  if (values.sku !== initial.sku) body.sku = values.sku;
  if (values.name !== initial.name) body.name = values.name;
  if (values.stock_unit !== initial.stock_unit && values.stock_unit !== "") body.stock_unit = values.stock_unit;
  if (values.net_content_quantity !== initial.net_content_quantity || values.net_content_unit !== initial.net_content_unit) {
    Object.assign(body, netContent(values));
  }
  if (values.is_active !== initial.is_active) body.is_active = values.is_active;
  return body;
}
