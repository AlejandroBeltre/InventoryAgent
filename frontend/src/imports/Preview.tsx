import type { TFunction } from "i18next";
import type React from "react";
import { useTranslation } from "react-i18next";

import type { ImportColumn, ImportPreviewRow } from "../api/types";
import { AmountCell, NOTHING } from "../data/cells";
import { formatDecimal } from "../i18n/decimals";
import { formatDate } from "../i18n/format";
import type { Language } from "../i18n/language";
import { unitName } from "../i18n/units";
import { useLanguage } from "../i18n/useLanguage";

const QUANTITIES: ReadonlySet<string> = new Set(["quantity", "on_hand", "moq", "pack_size", "net_content_quantity"]);
const AMOUNTS: ReadonlySet<string> = new Set(["unit_cost", "unit_price"]);
const DATES: ReadonlySet<string> = new Set(["date", "ordered_date", "received_date", "as_of_date"]);
const UNITS: ReadonlySet<string> = new Set(["stock_unit", "pack_unit", "net_content_unit"]);

/** A value as the data screens will show it once it is imported. */
function shown(t: TFunction, language: Language, key: string, value: unknown): React.ReactNode {
  if (value === null || value === undefined || value === "") {
    return NOTHING;
  }
  if (typeof value === "boolean") {
    if (key === "is_active") {
      return t(value ? "common.active" : "common.inactive");
    }
    return key === "is_stockout" ? (value ? t("field.is_stockout") : NOTHING) : String(value);
  }
  if (typeof value !== "string") {
    return JSON.stringify(value);
  }
  if (QUANTITIES.has(key)) {
    return formatDecimal(value, language);
  }
  if (AMOUNTS.has(key)) {
    return <AmountCell value={value} />;
  }
  if (DATES.has(key)) {
    return formatDate(value, language);
  }
  if (UNITS.has(key)) {
    return unitName(t, value);
  }
  return key === "source" && (value === "count" || value === "system") ? t(`source.${value}`) : value;
}

/** The first valid rows, in the columns of the template. */
export function Preview({ rows, columns }: { rows: ImportPreviewRow[]; columns: ImportColumn[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const title = t("import.preview_title", { count: rows.length });
  const align = (key: string): string | undefined => (QUANTITIES.has(key) || AMOUNTS.has(key) || key === "lead_time_days" ? "num" : undefined);
  return (
    <section className="block">
      <h3>{title}</h3>
      <div className="tablewrap" tabIndex={0} role="region" aria-label={title}>
        <table>
          <thead>
            <tr>
              <th scope="col" className="num">
                {t("import.col_row")}
              </th>
              {columns.map((column) => (
                <th scope="col" key={column.key} className={align(column.key)}>
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.row}>
                <td className="num">{row.row}</td>
                {columns.map((column) => (
                  <td key={column.key} className={align(column.key)}>
                    {shown(t, language, column.key, row.values[column.key])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
