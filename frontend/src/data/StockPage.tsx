import type React from "react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router";

import {
  listStockOverview,
  stockAdjustments,
  stockCounts,
  stockouts,
  type AdjustmentQuery,
  type CountQuery,
  type OrderingOf,
  type OverviewQuery,
  type StockoutQuery,
} from "../api/history";
import type { StockAdjustment, StockCount, StockOverviewRow, Stockout } from "../api/types";
import type { Column } from "../components/DataTable";
import { Icon } from "../components/Icon";
import { Tabs, type Tab } from "../components/Tabs";
import { formatDate } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { DateCell, ItemCell, QuantityCell } from "./cells";
import { HistoryNotes } from "./HistoryNotes";
import { ListHeading, ListScreen, ReadOnlyNotice, type ListDefinition } from "./ListScreen";

type StockTab = "overview" | "counts" | "adjustments" | "stockouts";

const TABS: readonly Tab<StockTab>[] = [
  { id: "overview", label: "stock.tab_overview" },
  { id: "counts", label: "stock.tab_counts" },
  { id: "adjustments", label: "stock.tab_adjustments" },
  { id: "stockouts", label: "stock.tab_stockouts" },
];

const LISTS: Record<StockTab, () => React.JSX.Element> = { overview: Overview, counts: Counts, adjustments: Adjustments, stockouts: Stockouts };

/** Stock: an overview of the latest counts, and the three kinds of record (flows.md S2-08 Stock). */
export function StockPage(): React.JSX.Element {
  const { t } = useTranslation();
  const [query, setQuery] = useSearchParams();
  const tab = TABS.find(({ id }) => id === query.get("tab"))?.id ?? "overview";
  const List = LISTS[tab];
  return (
    <>
      <ListHeading titleKey="stock.title" />
      <ReadOnlyNotice />
      <HistoryNotes deletion={tab !== "overview"} />
      <Tabs
        label={t("stock.title")}
        tabs={TABS}
        current={tab}
        onChange={(id) => {
          setQuery({ tab: id }, { replace: true });
        }}
      >
        <List key={tab} />
      </Tabs>
    </>
  );
}

/** The same on every tab. Changing tab clears the search, because each tab has its own address. */
const COPY = { title: "stock.title", searchPlaceholder: "items.search_placeholder", emptyTitle: "stock.empty_title", emptyBody: "stock.empty_body" } as const;

const OVERVIEW: ListDefinition<StockOverviewRow, OrderingOf<OverviewQuery>> = {
  path: "/stock",
  orderings: { item: { asc: "sku", desc: "-sku" } },
  load: ({ search, ordering, page, page_size }, signal) => listStockOverview({ search, ordering, page, page_size }, signal),
};

function Overview(): React.JSX.Element {
  const { t } = useTranslation();
  const columns = useMemo<Column<StockOverviewRow>[]>(
    () => [
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.sku} name={row.name} /> },
      {
        key: "on_hand",
        label: "stock.latest_count",
        numeric: true,
        cell: (row) => (row.latest_on_hand === null ? <span className="muted">{t("stock.no_count")}</span> : <QuantityCell value={row.latest_on_hand} unit={row.stock_unit} />),
      },
      { key: "date", label: "field.as_of_date", cell: (row) => <DateCell value={row.latest_count_date} /> },
      {
        // The API has no tier until the forecasting engine is connected (docs/design/api-needs.md N11).
        key: "tier",
        label: "field.tier",
        cell: () => (
          <span className="badge badge-neutral">
            <Icon name="circle" />
            {t("badge.not_evaluated")}
          </span>
        ),
      },
    ],
    [t],
  );
  return (
    <ListScreen<StockOverviewRow, OrderingOf<OverviewQuery>>
      embedded
      definition={OVERVIEW}
      copy={{ ...COPY, caption: "stock.tab_overview" }}
      columns={columns}
      rowName={(row) => row.name}
      notice={<div className="notes"><p className="hint">{t("stock.overview_note")}</p></div>}
    />
  );
}

const COUNTS: ListDefinition<StockCount, OrderingOf<CountQuery>> = {
  path: "/stock/counts",
  orderings: {
    date: { asc: "as_of_date", desc: "-as_of_date" },
    item: { asc: "item_sku", desc: "-item_sku" },
    on_hand: { asc: "on_hand", desc: "-on_hand" },
  },
  defaultDirection: "desc", // newest first
  fixed: { tab: "counts" },
  load: ({ search, ordering, page, page_size }, signal) => stockCounts.list({ search, ordering, page, page_size }, signal),
};

function Counts(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const columns = useMemo<Column<StockCount>[]>(
    () => [
      { key: "date", label: "field.as_of_date", sortable: true, cell: (row) => <DateCell value={row.as_of_date} /> },
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.item_sku} name={row.item_name} /> },
      { key: "on_hand", label: "field.on_hand", sortable: true, numeric: true, cell: (row) => <QuantityCell value={row.on_hand} unit={row.item_stock_unit} /> },
      { key: "source", label: "field.source", cell: (row) => t(`source.${row.source}`) },
      {
        key: "stockout",
        label: "field.is_stockout",
        cell: (row) =>
          row.is_stockout ? (
            <span className="badge badge-danger">
              <Icon name="error" />
              {t("field.is_stockout")}
            </span>
          ) : null,
      },
    ],
    [t],
  );
  return (
    <ListScreen<StockCount, OrderingOf<CountQuery>>
      embedded
      definition={COUNTS}
      copy={{ ...COPY, caption: "stock.tab_counts", create: "stock.new_count" }}
      columns={columns}
      rowName={(row) => `${row.item_name}, ${formatDate(row.as_of_date, language)}`}
    />
  );
}

const ADJUSTMENTS: ListDefinition<StockAdjustment, OrderingOf<AdjustmentQuery>> = {
  path: "/stock/adjustments",
  orderings: {
    date: { asc: "date", desc: "-date" },
    item: { asc: "item_sku", desc: "-item_sku" },
    delta: { asc: "delta", desc: "-delta" },
  },
  defaultDirection: "desc", // newest first
  fixed: { tab: "adjustments" },
  load: ({ search, ordering, page, page_size }, signal) => stockAdjustments.list({ search, ordering, page, page_size }, signal),
};

function Adjustments(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const columns = useMemo<Column<StockAdjustment>[]>(
    () => [
      { key: "date", label: "field.date", sortable: true, cell: (row) => <DateCell value={row.date} /> },
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.item_sku} name={row.item_name} /> },
      { key: "delta", label: "field.delta", sortable: true, numeric: true, cell: (row) => <QuantityCell value={row.delta} unit={row.item_stock_unit} signed /> },
      { key: "reason", label: "field.reason", cell: (row) => t(`reason.${row.reason}`) },
      { key: "note", label: "field.note", cell: (row) => row.note },
    ],
    [t],
  );
  return (
    <ListScreen<StockAdjustment, OrderingOf<AdjustmentQuery>>
      embedded
      definition={ADJUSTMENTS}
      copy={{ ...COPY, caption: "stock.tab_adjustments", create: "stock.new_adjustment" }}
      columns={columns}
      rowName={(row) => `${row.item_name}, ${formatDate(row.date, language)}`}
    />
  );
}

const STOCKOUTS: ListDefinition<Stockout, OrderingOf<StockoutQuery>> = {
  path: "/stock/stockouts",
  orderings: {
    start: { asc: "start_date", desc: "-start_date" },
    item: { asc: "item_sku", desc: "-item_sku" },
    end: { asc: "end_date", desc: "-end_date" },
  },
  defaultDirection: "desc", // newest first
  fixed: { tab: "stockouts" },
  load: ({ search, ordering, page, page_size }, signal) => stockouts.list({ search, ordering, page, page_size }, signal),
};

function Stockouts(): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const columns = useMemo<Column<Stockout>[]>(
    () => [
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.item_sku} name={row.item_name} /> },
      { key: "start", label: "field.start_date", sortable: true, cell: (row) => <DateCell value={row.start_date} /> },
      {
        key: "end",
        label: "field.end_date",
        sortable: true,
        cell: (row) => (row.end_date === null ? <span className="badge badge-warning">{t("stock.ongoing")}</span> : <DateCell value={row.end_date} />),
      },
    ],
    [t],
  );
  return (
    <ListScreen<Stockout, OrderingOf<StockoutQuery>>
      embedded
      definition={STOCKOUTS}
      copy={{ ...COPY, caption: "stock.tab_stockouts", create: "stock.new_stockout" }}
      columns={columns}
      rowName={(row) => `${row.item_name}, ${formatDate(row.start_date, language)}`}
    />
  );
}
