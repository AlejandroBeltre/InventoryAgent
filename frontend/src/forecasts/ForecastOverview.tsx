import type { TFunction } from "i18next";
import type React from "react";
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation } from "react-router";

import { useOnline } from "../api/connectivity";
import { downloadTierReport, getTierReport, startRun } from "../api/forecasts";
import { listStockOverview, type OrderingOf, type OverviewQuery } from "../api/history";
import type { ForecastRun, StockOverviewRow, TierReport } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { canEditData } from "../auth/roles";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import type { Column } from "../components/DataTable";
import { Icon } from "../components/Icon";
import { useToast } from "../components/toastContext";
import { useFailure } from "../components/useFailure";
import { ItemCell, NOTHING, QuantityCell } from "../data/cells";
import { ListScreen, type FilterField, type ListDefinition } from "../data/ListScreen";
import { useLoad } from "../data/useLoad";
import { formatDate, formatDay, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { DownloadButton } from "../imports/DownloadButton";
import { useDownload } from "../imports/useDownload";
import { LoadFailedBanner, LoadingState } from "../shell/States";
import { ForecastBadges, TierBadge, TIERS } from "./badges";
import { expected, expectedQuantity } from "./forecastText";
import { isWorking, useForecastRuns, type Runs } from "./useForecastRuns";

const DAY_MS = 86_400_000;
const NO_TIER = "none";

type Overview = ListDefinition<StockOverviewRow, OrderingOf<OverviewQuery>>;

const FLAGS = {
  INSUFFICIENT_DATA: "badge.insufficient",
  STALE_DATA: "badge.stale",
  INCONSISTENT_STOCK: "forecast.status_stock",
  FAILED: "forecast.status_failed",
  NOT_EVALUATED: "badge.not_evaluated",
} as const satisfies Record<NonNullable<OverviewQuery["forecast_status"]>, string>;

const LIST: Overview = {
  path: "/stock",
  orderings: { item: { asc: "sku", desc: "-sku" }, tier: { asc: "tier", desc: "-tier" } },
  filters: [
    { name: "tier", values: [...TIERS.map(String), NO_TIER] },
    { name: "status", values: Object.keys(FLAGS) },
  ],
  load: ({ search, filters, ordering, page, page_size }, signal) =>
    // useListParams lets only the values above through.
    listStockOverview({ search, ordering, page, page_size, tier: filters["tier"] as OverviewQuery["tier"], forecast_status: filters["status"] as OverviewQuery["forecast_status"] }, signal),
};

const COPY = { title: "stock.title", caption: "stock.tab_overview", searchPlaceholder: "items.search_placeholder", emptyTitle: "stock.empty_title", emptyBody: "stock.empty_body" } as const;

const statusFilter = (t: TFunction): FilterField => ({ kind: "select", label: t("field.status"), options: Object.entries(FLAGS).map(([value, label]) => ({ value, label: t(label) })) });

/** Every active item with its tier, its forecast and what to know about it (flows.md "S4-09"). */
export function ForecastOverview(): React.JSX.Element {
  const { runs, error, refresh } = useForecastRuns();
  const failed = error === null ? null : <LoadFailedBanner error={error} onRetry={refresh} />;
  if (runs === null) {
    return failed ?? <LoadingState />;
  }
  return (
    <>
      {failed}
      <LatestRunBanner runs={runs} />
      {runs.completed === null ? <NoForecast working={isWorking(runs.latest)} onStarted={refresh} /> : <ForecastList run={runs.completed} runs={runs} onStarted={refresh} />}
    </>
  );
}

/** A run in progress, or the last one failed. Then the numbers on the page are older (NFR-1). */
function LatestRunBanner({ runs: { latest, completed } }: { runs: Runs }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  if (latest === null) {
    return null;
  }
  if (isWorking(latest)) {
    const total = latest.total_items;
    const done = latest.forecast_items + latest.insufficient_items + latest.failed_items;
    return (
      <Banner kind="info" title={t("forecast.running_title")} liveOff>
        <p>{total === null ? t("forecast.queued_body") : t("forecast.running_body", { done, total })}</p>
        <progress aria-label={t("forecast.running_title")} value={total === null ? undefined : done} max={total === null || total === 0 ? 1 : total} />
      </Banner>
    );
  }
  if (latest.error === null) {
    return null;
  }
  return (
    <Banner kind="danger" title={t("forecast.failed_title")}>
      <p>{latest.error.message}</p>
      {completed === null ? null : <p>{t("forecast.failed_old", { date: formatDay(completed.created_at, language) })}</p>}
      <ErrorCodeLine code={latest.error.code} />
    </Banner>
  );
}

/** The Run forecast button, for those who may start one, and why the last press did not work. */
function useRunButton(working: boolean, onStarted: () => void): { button: React.JSX.Element | null; problem: React.JSX.Element | null } {
  const { t } = useTranslation();
  const { state } = useAuth();
  const online = useOnline();
  const toast = useToast();
  const failure = useFailure();
  const [starting, setStarting] = useState(false);
  const off = !online || working || starting || failure.blocked;

  const start = async (): Promise<void> => {
    failure.clear();
    setStarting(true);
    try {
      await startRun();
      toast("forecast.run_started");
    } catch (error) {
      failure.set(error);
    } finally {
      setStarting(false);
      onStarted(); // also after a refusal: a colleague may have started one
    }
  };

  const button = canEditData(state.user?.role ?? null) ? (
    <button
      type="button"
      className="btn btn-primary"
      aria-disabled={off ? true : undefined}
      onClick={() => {
        if (!off) {
          void start();
        }
      }}
    >
      <Icon name="play_arrow" />
      {t("forecast.run")}
    </button>
  ) : null;
  return { button, problem: failure.error === null ? null : <ErrorBanner error={failure.error} /> };
}

function NoForecast({ working, onStarted }: { working: boolean; onStarted: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  const { button, problem } = useRunButton(working, onStarted);
  return (
    <>
      {problem}
      <div className="empty">
        <h2>{t("forecast.none_title")}</h2>
        <p>{t(button === null ? "forecast.none_read_only" : "forecast.none_body")}</p>
        {button === null ? null : <div className="actions">{button}</div>}
      </div>
    </>
  );
}

interface Counts {
  report: TierReport;
  stale: number;
}

function ForecastList({ run, runs, onStarted }: { run: ForecastRun; runs: Runs; onStarted: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { search } = useLocation();
  const working = isWorking(runs.latest);
  const { button, problem } = useRunButton(working, onStarted);
  const download = useDownload();
  const counts = useLoad(
    useCallback(
      async (signal: AbortSignal): Promise<Counts> => {
        const [report, stale] = await Promise.all([getTierReport(run.id, signal), listStockOverview({ forecast_status: "STALE_DATA", page_size: 1 }, signal)]);
        return { report, stale: stale.count };
      },
      [run.id],
    ),
  );

  const columns = useMemo<Column<StockOverviewRow>[]>(
    () => [
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.sku} name={row.name} /> },
      {
        key: "on_hand",
        label: "stock.latest_count",
        numeric: true,
        cell: (row) =>
          row.latest_on_hand === null ? (
            <span className="muted">{t("stock.no_count")}</span>
          ) : (
            <>
              <QuantityCell value={row.latest_on_hand} unit={row.stock_unit} />
              {row.latest_count_date === null ? null : <span className="sub">{formatDate(row.latest_count_date, language)}</span>}
            </>
          ),
      },
      {
        key: "forecast",
        label: "forecast.week_column",
        numeric: true,
        cell: ({ forecast, stock_unit: unit }) => {
          const week = forecast?.first_period ?? null;
          return week === null ? (
            <span className="muted">{NOTHING}</span>
          ) : (
            <>
              {expectedQuantity(t, language, week.median, unit)}
              <span className="sub">{t("forecast.range", { low: expected(week.low, language), high: expected(week.high, language) })}</span>
            </>
          );
        },
      },
      {
        key: "tier",
        label: "field.tier",
        sortable: true,
        cell: ({ forecast }) => (forecast === null || forecast.tier === null ? <span className="muted">{NOTHING}</span> : <TierBadge tier={forecast.tier} />),
      },
      { key: "status", label: "field.status", cell: ({ forecast }) => <ForecastBadges forecast={forecast} /> },
    ],
    [t, language],
  );

  const age = Math.floor((runs.askedAt - Date.parse(run.created_at)) / DAY_MS);
  const stale = counts.data?.stale ?? 0;
  const missing = run.missing_sales;
  return (
    <>
      <div className="runline">
        <p>{t("forecast.run_info", { date: formatDay(run.created_at, language), cutoff: formatDate(run.data_cutoff, language), week: formatDate(run.first_week, language) })}</p>
        <DownloadButton download={download} label={t("forecast.download_report")} get={() => downloadTierReport(run.id)} fileName={`tier-report-${run.data_cutoff}.csv`} />
        {button}
      </div>
      {problem}
      {download.failure.error === null ? null : <ErrorBanner error={download.failure.error} />}
      {missing === null ? null : (
        <Banner kind="warning" title={t("forecast.missing_title", { count: missing.weeks })}>
          <p>{t("forecast.missing_body", { first: formatDate(missing.first_day, language), last: formatDate(missing.last_day, language) })}</p>
        </Banner>
      )}
      {working || age <= run.review_period_days ? null : (
        <Banner kind="warning" title={t("forecast.old_title", { count: age })}>
          {button === null ? null : <p>{t("forecast.old_body")}</p>}
        </Banner>
      )}
      {counts.error === null ? null : <LoadFailedBanner error={counts.error} onRetry={counts.reload} />}
      {counts.error !== null || stale === 0 ? null : (
        <Banner kind="warning" title={t("banner.stale_title", { count: stale })}>
          <p>{t("banner.stale_body")}</p>
        </Banner>
      )}
      <ListScreen<StockOverviewRow, OrderingOf<OverviewQuery>>
        embedded
        definition={LIST}
        copy={COPY}
        columns={columns}
        rowName={(row) => row.name}
        filterFields={{ status: statusFilter(t) }}
        dataVersion={run.id}
        rowClass={(row) => (row.forecast?.status === "INSUFFICIENT_DATA" ? "nodata" : undefined)}
        rowAction={(row) =>
          row.forecast === null ? null : (
            <Link className="btn btn-icon btn-quiet" to={`/stock/forecasts/${String(row.forecast.id)}`} state={{ list: search }} aria-label={`${t("forecast.view")}: ${row.name}`} title={t("forecast.view")}>
              <Icon name="show_chart" />
            </Link>
          )
        }
        filterTiles={(filters, setFilter) =>
          counts.data === null || counts.error !== null ? null : (
            <TierTiles
              report={counts.data.report}
              current={filters["tier"] ?? ""}
              onChange={(tier) => {
                setFilter("tier", tier);
              }}
            />
          )
        }
      />
    </>
  );
}

/** How many items are at each tier. A tile is also the filter of the list: press it again to undo. */
function TierTiles({ report, current, onChange }: { report: TierReport; current: string; onChange: (tier: string) => void }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const withoutTier = report.failed_items + report.not_covered_items;
  const tile = (value: string, items: number, label: string, help: string): React.JSX.Element => (
    <button
      key={value}
      type="button"
      className="tile"
      aria-pressed={current === value}
      onClick={() => {
        onChange(current === value ? "" : value);
      }}
    >
      <b>{formatNumber(items, language)}</b> <span>{label}</span> <small>{help}</small>
    </button>
  );
  return (
    <div className="tiles" role="group" aria-label={t("forecast.tiers_label")}>
      {TIERS.map((tier) => tile(String(tier), report.tiers.find((count) => count.tier === tier)?.items ?? 0, t("badge.tier_label", { n: tier, name: t(`badge.tier.${tier}`) }), t(`forecast.tier_short.${tier}`)))}
      {withoutTier === 0 && current !== NO_TIER ? null : tile(NO_TIER, withoutTier, t("forecast.no_tier"), t("forecast.tier_short.none"))}
    </div>
  );
}
