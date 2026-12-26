// Unit names from the design copy, by the API's unit code (S2-21). The word always comes from
// unit.<code>; a code this build has no copy for shows the API's own localised name, never blank.

import type { TFunction } from "i18next";

import type { StockUnitCode, Unit } from "../api/types";
import type { SelectGroup } from "../components/Field";
import { formatNumber } from "./format";
import type { Language } from "./language";
import type { resources } from "./index";

type CopyKey = keyof typeof resources.en.translation;
type AbbreviationKey = Extract<CopyKey, `unit.${string}.abbr`>;

const NAMES = {
  g: "unit.g",
  kg: "unit.kg",
  oz: "unit.oz",
  lb: "unit.lb",
  ml: "unit.ml",
  l: "unit.l",
  fl_oz: "unit.fl_oz",
  gal: "unit.gal",
  unit: "unit.unit",
  dozen: "unit.dozen",
  bag: "unit.bag",
  sack: "unit.sack",
  box: "unit.box",
  bottle: "unit.bottle",
  can: "unit.can",
  pack: "unit.pack",
  bar: "unit.bar",
  jar: "unit.jar",
  pallet: "unit.pallet",
} as const satisfies Record<StockUnitCode, CopyKey>;

const ABBREVIATIONS: Readonly<Record<string, AbbreviationKey | undefined>> = {
  g: "unit.g.abbr",
  kg: "unit.kg.abbr",
  oz: "unit.oz.abbr",
  lb: "unit.lb.abbr",
  ml: "unit.ml.abbr",
  l: "unit.l.abbr",
  fl_oz: "unit.fl_oz.abbr",
  gal: "unit.gal.abbr",
};

const KINDS = ["weight", "volume", "count", "packaging"] as const;
export type UnitKind = (typeof KINDS)[number];
export const ALL_KINDS: readonly UnitKind[] = KINDS;
export const PACK_KINDS: readonly UnitKind[] = ["packaging"];
export const NET_CONTENT_KINDS: readonly UnitKind[] = ["weight", "volume"];

function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function word(t: TFunction, code: string, count: number, fallback: string = code): string {
  const key = (NAMES as Readonly<Record<string, (typeof NAMES)[StockUnitCode] | undefined>>)[code];
  return key === undefined ? fallback : t(key, { count });
}

/** Singular name with a capital, as a label: "Bag", "Bolsa". */
export function unitName(t: TFunction, code: string, fallback?: string): string {
  return capitalise(word(t, code, 1, fallback));
}

/** The word that follows a quantity (decimal text): "bag" after 1 or -1, "bags" after anything else. */
export function unitWord(t: TFunction, code: string, quantity: string): string {
  return word(t, code, /^-?0*1(\.0+)?$/.test(quantity) ? 1 : 2);
}

/** Options for a unit select, one group per kind; weight and volume show the abbreviation too. */
export function unitGroups(t: TFunction, units: readonly Unit[], kinds: readonly UnitKind[]): SelectGroup[] {
  return kinds.map((kind) => ({
    label: t(`unit.kind.${kind}`),
    options: units
      .filter((unit) => unit.kind === kind)
      .map((unit) => {
        const name = unitName(t, unit.code, unit.name);
        const short = NET_CONTENT_KINDS.includes(kind) ? ` (${abbreviation(t, unit.code, unit.abbreviation)})` : "";
        return { value: unit.code, label: `${name}${short}` };
      }),
  }));
}

function abbreviation(t: TFunction, code: string, fallback: string = code): string {
  const key = ABBREVIATIONS[code];
  return key === undefined ? fallback : t(key);
}

/** "5 lb", or null when the item has no net content. */
export function netContentText(t: TFunction, language: Language, quantity: string | null, unit: string | null): string | null {
  if (quantity === null || unit === null) {
    return null;
  }
  // numeric(…, 3) from the API; three decimals is also Intl's default maximum, so nothing is rounded.
  return t("net.label", { qty: formatNumber(Number(quantity), language, { maximumFractionDigits: 3 }), unit: abbreviation(t, unit) });
}
