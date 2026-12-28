import type React from "react";
import { useTranslation } from "react-i18next";

import type { ForecastDetail } from "../api/types";
import { formatDate, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { expected } from "./forecastText";

/** Each row is its key (the ISO week) and its cells: the week, then numbers. */
export function WeekTable({ caption, headers, rows }: { caption: string; headers: string[]; rows: [string, ...React.ReactNode[]][] }): React.JSX.Element {
  const align = (index: number): string | undefined => (index === 0 ? undefined : "num");
  return (
    <div className="tablewrap" tabIndex={0} role="region" aria-label={caption}>
      <table>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {headers.map((header, index) => (
              <th scope="col" key={header} className={align(index)}>
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(([week, ...cells]) => (
            <tr key={week}>
              {cells.map((cell, index) => (
                <td key={headers[index]} className={align(index)}>
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The numbers of the chart: low, middle and high of each week, and what the range means. */
export function ForecastWeeks({ forecast }: { forecast: Pick<ForecastDetail, "periods" | "low_level" | "high_level"> }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { periods, low_level: low, high_level: high } = forecast;
  return (
    <>
      <WeekTable
        caption={t("forecast.weeks_title")}
        headers={[t("forecast.week_of"), t("forecast.low"), t("forecast.median"), t("forecast.high")]}
        rows={periods.map((week) => [week.week_start, formatDate(week.week_start, language), expected(week.low, language), <b key="median">{expected(week.median, language)}</b>, expected(week.high, language)])}
      />
      {low === null || high === null ? null : <p className="hint">{t("forecast.range_help", { share: formatNumber(high - low, language, { style: "percent" }) })}</p>}
    </>
  );
}
