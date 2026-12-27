// What the selects of the record forms offer. The record's own item, supplier or part is always
// among the options, also when it is inactive by now: a select never shows less than was saved.

import type { TFunction } from "i18next";

import type { Item } from "../api/types";
import type { SelectOption } from "../components/Field";
import { unitName } from "../i18n/units";

export type ItemChoice = Pick<Item, "id" | "sku" | "name" | "stock_unit">;

export interface NamedChoice {
  id: number;
  name: string;
}

export function itemOf(row: { item: number; item_sku: string; item_name: string; item_stock_unit: string }): ItemChoice {
  return { id: row.item, sku: row.item_sku, name: row.item_name, stock_unit: row.item_stock_unit as Item["stock_unit"] };
}

export function withCurrent<Choice extends { id: number }>(choices: readonly Choice[] | null, current: Choice | null): Choice[] {
  const rows = [...(choices ?? [])];
  return current === null || rows.some(({ id }) => id === current.id) ? rows : [current, ...rows];
}

/** "ARR-001 · Arroz selecto (Bag)". */
export function itemOptions(t: TFunction, items: readonly ItemChoice[]): SelectOption[] {
  return items.map((item) => ({ value: String(item.id), label: `${item.sku} \u00B7 ${item.name} (${unitName(t, item.stock_unit)})` }));
}

export function namedOptions(choices: readonly NamedChoice[]): SelectOption[] {
  return choices.map(({ id, name }) => ({ value: String(id), label: name }));
}

/** The item a form has chosen, if any. */
export function chosen<Choice extends { id: number }>(choices: readonly Choice[], value: string): Choice | null {
  return choices.find(({ id }) => String(id) === value) ?? null;
}
