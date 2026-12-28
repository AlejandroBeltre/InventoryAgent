import type React from "react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useParams } from "react-router";

import { getItem } from "../api/catalog";
import { getForecast } from "../api/forecasts";
import type { ForecastDetail } from "../api/types";
import { Banner, ErrorCodeLine } from "../components/Banner";
import { SelectField } from "../components/Field";
import { Icon } from "../components/Icon";
import { usePageTitle } from "../components/usePageTitle";
import { NOTHING } from "../data/cells";
import { parseRecordId } from "../data/RecordScreen";
import { useLoad } from "../data/useLoad";
import { formatDecimal } from "../i18n/decimals";
import { formatDate, formatDay, formatNumber } from "../i18n/format";
import { unitWord } from "../i18n/units";
import { useLanguage } from "../i18n/useLanguage";
import { ErrorState, LoadingState, NotFoundState } from "../shell/States";
import { ForecastBadges, TierBadge } from "./badges";
import { ForecastChart } from "./ForecastChart";
import { expected } from "./forecastText";

const SPANS = { "26": 26, "52": 52, all: Infinity } as const;
type Span = keyof typeof SPANS;
const isSpan = (value: string): value is Span => value in SPANS;

export function ForecastPage(): React.JSX.Element {
  const id = parseRecordId(useParams()["id"]);
  return id === null ? <NotFoundState /> : <LoadedForecast key={id} id={id} />;
}

function LoadedForecast({ id }: { id: number }): React.JSX.Element {
  const { language } = useLanguage();
  // What to add comes from the API in the language of the request.
  const load = useCallback((signal: AbortSignal) => loadIn(language, id, signal), [language, id]);
  const { data, error, reload } = useLoad(load);
  if (error !== null) {
    return <ErrorState error={error} onRetry={reload} />;
  }
  return data === null ? <LoadingState /> : <Forecast forecast={data.forecast} hasRule={data.hasRule} />;
}

interface PageData {
  forecast: ForecastDetail;
  /** The item is at tier 0 and has a manual minimum and maximum, so proposals use those. */
  hasRule: boolean;
}

async function loadIn(_language: string, id: number, signal: AbortSignal): Promise<PageData> {
  const forecast = await getForecast(id, signal);
  if (forecast.status !== "INSUFFICIENT_DATA" || forecast.tier !== 0) {
    return { forecast, hasRule: false };
  }
  // The rule is part of the item, not of the forecast. Both are set or neither is.
  const item = await getItem(forecast.item, signal);
  return { forecast, hasRule: item.min_stock !== null };
}

/** One item's forecast: the chart, the numbers, what would raise the tier and how it was made. */
function Forecast({ forecast, hasRule }: PageData): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useLocation();
  const list = (state as { list?: string } | null)?.list ?? "";
  usePageTitle("forecast.title");
  return (
    <>
      <p className="crumb">
        <Link className="btn btn-quiet" to={`/stock${list}`}>
          <Icon name="arrow_back" />
          {t("stock.title")}
        </Link>
      </p>
      <h1>{forecast.item_name}</h1>
      <p className="pills">
        <span className="mono">{forecast.item_sku}</span>
        {forecast.tier === null ? null : <TierBadge tier={forecast.tier} />}
        <ForecastBadges forecast={forecast} />
      </p>
      <Outcome forecast={forecast} hasRule={hasRule} />
    </>
  );
}

function Outcome({ forecast, hasRule }: PageData): React.JSX.Element {
  const { t } = useTranslation();
  const stale = forecast.tier_reasons.includes("STALE_DATA");
  switch (forecast.status) {
    case "FAILED":
      return (
        <Banner kind="danger" title={t("forecast.item_failed_title")}>
          <p>{t("forecast.item_failed_body")}</p>
          <ErrorCodeLine code={forecast.status} />
        </Banner>
      );
    case "INSUFFICIENT_DATA":
      return (
        <>
          <Banner kind="danger" role="status" title={t(stale ? "forecast.stale_title" : "forecast.insufficient_title")}>
            <p>{t(!hasRule ? "forecast.insufficient_body" : stale ? "forecast.stale_rule_body" : "forecast.insufficient_rule_body")}</p>
            <ErrorCodeLine code={forecast.status} />
          </Banner>
          <Needs forecast={forecast} />
        </>
      );
    case "OK":
      return <Numbers forecast={forecast} />;
  }
}

function Needs({ forecast }: { forecast: ForecastDetail }): React.JSX.Element | null {
  const { t } = useTranslation();
  if (forecast.tier !== 3 && forecast.tier_needs.length === 0) {
    return null;
  }
  return (
    <section className="card">
      <h2>{t("forecast.needs_title")}</h2>
      {forecast.tier === 3 ? (
        <p>{t("forecast.needs_top")}</p>
      ) : (
        <ul className="effects">
          {forecast.tier_needs.map((need) => (
            <li key={need.code}>{need.message}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Numbers({ forecast }: { forecast: ForecastDetail }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [span, setSpan] = useState<Span>("52");
  const { periods, item_stock_unit: unit, low_level: low, high_level: high } = forecast;
  const history = forecast.history.slice(-SPANS[span]);
  const hasStockout = history.some((week) => week.state === "stockout");
  return (
    <>
      <section className="card chartcard">
        <div className="charthead">
          <h2>{t("forecast.chart_title", { unit: unitWord(t, unit, "2") })}</h2>
          <SelectField
            id="history-shown"
            label={t("forecast.history_shown")}
            value={span}
            options={(["26", "52", "all"] as const).map((value) => ({ value, label: t(`forecast.history_${value}`) }))}
            onChange={(value) => {
              if (isSpan(value)) {
                setSpan(value);
              }
            }}
          />
        </div>
        <ForecastChart history={history} periods={periods} unit={unit} />
        {hasStockout ? <p className="hint">{t("forecast.stockout_note")}</p> : null}
      </section>
      <div className="split">
        <section className="card">
          <h2>{t("forecast.weeks_title")}</h2>
          <WeekTable
            caption={t("forecast.weeks_title")}
            headers={[t("forecast.week_of"), t("forecast.low"), t("forecast.median"), t("forecast.high")]}
            rows={periods.map((week) => [week.week_start, formatDate(week.week_start, language), expected(week.low, language), <b key="median">{expected(week.median, language)}</b>, expected(week.high, language)])}
          />
          {low === null || high === null ? null : <p className="hint">{t("forecast.range_help", { share: formatNumber(high - low, language, { style: "percent" }) })}</p>}
          <details>
            <summary>{t("forecast.past_table")}</summary>
            <WeekTable
              caption={t("forecast.past_table")}
              headers={[t("forecast.week_of"), t("forecast.sold")]}
              rows={[...history].reverse().map((week) => [
                week.week_start,
                <>
                  {formatDate(week.week_start, language)} {week.state === "stockout" ? <span className="badge badge-danger">{t("forecast.legend_stockout")}</span> : null}
                </>,
                formatDecimal(week.sold, language),
              ])}
            />
          </details>
        </section>
        <div>
          <Needs forecast={forecast} />
          <section className="card">
            <h2>{t("forecast.details_title")}</h2>
            <dl className="facts">
              <dt>{t("forecast.made_on")}</dt>
              <dd>{formatDay(forecast.created_at, language)}</dd>
              <dt>{t("forecast.data_cutoff")}</dt>
              <dd>{formatDate(forecast.data_cutoff, language)}</dd>
              <dt>{t("forecast.last_data")}</dt>
              <dd>{forecast.last_data_date === null ? NOTHING : formatDate(forecast.last_data_date, language)}</dd>
              <dt>{t("forecast.model")}</dt>
              <dd className="mono">{forecast.model_name}</dd>
            </dl>
          </section>
        </div>
      </div>
    </>
  );
}

/** Each row is its key (the ISO week) and its cells: the week, then numbers. */
function WeekTable({ caption, headers, rows }: { caption: string; headers: string[]; rows: [string, ...React.ReactNode[]][] }): React.JSX.Element {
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
