import type { TFunction } from "i18next";
import type React from "react";
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useSearchParams } from "react-router";

import type { OrderingOf } from "../api/history";
import { listItemPlans, listProposals, newestProposalRun, type ItemPlanQuery, type ProposalQuery } from "../api/proposals";
import type { ItemPlan, Proposal, ProposalRun } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { canApprove, canEditData } from "../auth/roles";
import { Banner } from "../components/Banner";
import type { Column } from "../components/DataTable";
import { Tabs, type Tab } from "../components/Tabs";
import { ItemCell } from "../data/cells";
import { ListHeading, ListScreen, type FilterField, type ListDefinition } from "../data/ListScreen";
import { useLoad } from "../data/useLoad";
import { Badge } from "../forecasts/badges";
import { formatDateTime, formatDay, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { ErrorState, LoadingState } from "../shell/States";
import { GenerateButton } from "./GenerateButton";
import { Expiry, RiskPills, StatePill, Total } from "./parts";

type QueueTab = "review" | "decided" | "none";
type ProposalOrdering = OrderingOf<ProposalQuery>;
type PlanOrdering = OrderingOf<ItemPlanQuery>;

const TABS: readonly Tab<QueueTab>[] = [
  { id: "review", label: "proposal.tab_review" },
  { id: "decided", label: "proposal.tab_decided" },
  { id: "none", label: "proposal.tab_not_ordered" },
];

/** Purchase order proposals: those that wait, those that are done, and the items without one (flows.md "S5-09"). */
export function ProposalsPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useAuth();
  const [query, setQuery] = useSearchParams();
  const tab = TABS.find(({ id }) => id === query.get("tab"))?.id ?? "review";
  const [version, setVersion] = useState(0);
  const { data, error, reload } = useLoad(useCallback(async (signal: AbortSignal) => ({ run: await newestProposalRun(signal) }), []));

  if (error !== null) {
    return <ErrorState error={error} onRetry={reload} />;
  }
  if (data === null) {
    return <LoadingState />;
  }
  const { run } = data;
  const generate = canEditData(state.user?.role ?? null) ? (
    <GenerateButton
      onGenerated={() => {
        setQuery({}, { replace: true });
      }}
      onSettled={() => {
        reload(); // also after a refusal: a colleague may have generated them
        setVersion((current) => current + 1);
      }}
    />
  ) : null;
  if (run === null) {
    return (
      <>
        <ListHeading titleKey="proposal.title" />
        <div className="empty">
          <h2>{t("proposal.never_title")}</h2>
          <p>{t(generate === null ? "proposal.never_read_only" : "proposal.never_body")}</p>
          {generate === null ? null : <div className="actions">{generate}</div>}
        </div>
      </>
    );
  }
  return (
    <>
      <ListHeading titleKey="proposal.title">{generate}</ListHeading>
      <p>{t("proposal.intro")}</p>
      <RunSummary run={run} warn={tab !== "none"} />
      <Tabs
        label={t("proposal.title")}
        tabs={TABS}
        current={tab}
        onChange={(id) => {
          setQuery(id === "review" ? {} : { tab: id }, { replace: true });
        }}
      >
        {tab === "review" ? <Waiting version={version} /> : tab === "decided" ? <Decided version={version} /> : <NotOrdered key={run.id} run={run.id} />}
      </Tabs>
    </>
  );
}

/** When the current proposals were made, and how many items could not be planned (NFR-1). */
function RunSummary({ run, warn }: { run: ProposalRun; warn: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const unplanned = run.insufficient_items + run.failed_items;
  return (
    <>
      <p className="muted">
        {t("proposal.run_info", {
          date: formatDateTime(run.created_at, language),
          total: formatNumber(run.total_items, language),
          order: formatNumber(run.order_items, language),
          no_order: formatNumber(run.no_order_items, language),
        })}
      </p>
      {warn && unplanned > 0 ? (
        <Banner kind="warning" title={t("proposal.unplanned_title", { count: unplanned })}>
          <p>{t("proposal.unplanned_body")}</p>
        </Banner>
      ) : null}
    </>
  );
}

const TOTAL = { asc: "total", desc: "-total" } as const;
const SUPPLIER = { asc: "supplier_name", desc: "-supplier_name" } as const;

const WAITING: ListDefinition<Proposal, ProposalOrdering> = {
  path: "/proposals",
  orderings: { expires: { asc: "expires_at", desc: "-expires_at" }, supplier: SUPPLIER, total: TOTAL },
  load: ({ search, ordering, page, page_size }, signal) => listProposals({ search, ordering, page, page_size, waiting: true }, signal),
};

const CLOSED_STATES = ["approved", "ordered", "rejected", "expired", "cancelled"] as const;

const DECIDED: ListDefinition<Proposal, ProposalOrdering> = {
  path: "/proposals",
  orderings: { changed: { asc: "state_changed_at", desc: "-state_changed_at" }, supplier: SUPPLIER, total: TOTAL },
  defaultDirection: "desc", // the latest decision first
  fixed: { tab: "decided" },
  filters: [{ name: "status", values: CLOSED_STATES }],
  load: ({ search, filters, ordering, page, page_size }, signal) =>
    // useListParams lets only the values above through.
    listProposals({ search, ordering, page, page_size, waiting: false, state: filters["status"] as ProposalQuery["state"] }, signal),
};

const COPY = { title: "proposal.title", searchPlaceholder: "proposal.search" } as const;

const rowName = (t: TFunction, row: Proposal): string => `${row.supplier_name}, ${t("proposal.number", { id: row.id })}`;

function useSharedColumns(): Column<Proposal>[] {
  const { t } = useTranslation();
  const { language } = useLanguage();
  return useMemo<Column<Proposal>[]>(
    () => [
      {
        key: "supplier",
        label: "field.supplier",
        sortable: true,
        cell: (row) => (
          <>
            <b>{row.supplier_name}</b>
            <span className="sub">
              {t("proposal.number", { id: row.id })}
              {row.created_by_me ? ` \u00B7 ${t("proposal.by_you")}` : null}
            </span>
          </>
        ),
      },
      { key: "items", label: "proposal.items", numeric: true, cell: (row) => formatNumber(row.line_count, language) },
      { key: "total", label: "proposal.total", sortable: true, numeric: true, cell: (row) => <Total value={row.total} currency={row.currency_code} /> },
      { key: "risk", label: "proposal.risk", cell: (row) => <RiskPills proposal={row} /> },
    ],
    [t, language],
  );
}

/** Opens the proposal, and remembers this list for the way back. */
function OpenLink({ row, review = false }: { row: Proposal; review?: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  const { search } = useLocation();
  const text = t(review ? "proposal.review" : "common.view");
  return (
    <Link className={review ? "btn btn-primary" : "btn"} to={`/proposals/${String(row.id)}`} state={{ list: search }} aria-label={`${text}: ${rowName(t, row)}`}>
      {text}
    </Link>
  );
}

function Waiting({ version }: { version: number }): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useAuth();
  const review = canApprove(state.user?.role ?? null);
  const shared = useSharedColumns();
  const columns = useMemo<Column<Proposal>[]>(() => [...shared, { key: "expires", label: "proposal.expires", sortable: true, cell: (row) => <Expiry at={row.expires_at} /> }], [shared]);
  return (
    <ListScreen<Proposal, ProposalOrdering>
      key="review"
      embedded
      definition={WAITING}
      copy={{ ...COPY, caption: "proposal.tab_review", emptyTitle: "proposal.none_title", emptyBody: "proposal.none_body", emptyReadOnly: "proposal.none_body" }}
      columns={columns}
      rowName={(row) => rowName(t, row)}
      rowAction={(row) => <OpenLink row={row} review={review} />}
      dataVersion={version}
    />
  );
}

function Decided({ version }: { version: number }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const shared = useSharedColumns();
  const columns = useMemo<Column<Proposal>[]>(
    () => [
      ...shared,
      { key: "state", label: "field.status", cell: (row) => <StatePill state={row.state} /> },
      { key: "changed", label: "proposal.closed_on", sortable: true, cell: (row) => <span className="nowrap">{row.state_changed_at === null ? null : formatDay(row.state_changed_at, language)}</span> },
    ],
    [shared, language],
  );
  const status: FilterField = { kind: "select", label: t("field.status"), options: CLOSED_STATES.map((value) => ({ value, label: t(`proposal.state.${value}`) })) };
  return (
    <ListScreen<Proposal, ProposalOrdering>
      key="decided"
      embedded
      definition={DECIDED}
      copy={{ ...COPY, caption: "proposal.tab_decided", emptyTitle: "proposal.none_earlier" }}
      columns={columns}
      rowName={(row) => rowName(t, row)}
      filterFields={{ status }}
      rowAction={(row) => <OpenLink row={row} />}
      dataVersion={version}
    />
  );
}

const RESULTS = ["INSUFFICIENT_DATA", "FAILED", "NO_ORDER"] as const;

function NotOrdered({ run }: { run: number }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const definition = useMemo<ListDefinition<ItemPlan, PlanOrdering>>(
    () => ({
      path: "/proposals",
      orderings: { item: { asc: "item_sku", desc: "-item_sku" } },
      fixed: { tab: "none" },
      filters: [{ name: "status", values: RESULTS }],
      load: ({ search, filters, ordering, page, page_size }, signal) => {
        void language; // the reasons come in the language of the request
        return listItemPlans({ run, ordered: false, search, ordering, page, page_size, status: filters["status"] as ItemPlanQuery["status"] }, signal);
      },
    }),
    [run, language],
  );
  const columns = useMemo<Column<ItemPlan>[]>(
    () => [
      { key: "item", label: "field.item", sortable: true, cell: (row) => <ItemCell sku={row.item_sku} name={row.item_name} /> },
      { key: "status", label: "field.status", cell: ({ status }) => (status === "NO_ORDER" ? <span className="badge badge-neutral">{t("proposal.result.NO_ORDER")}</span> : status === "ORDER" ? null : <Badge kind="danger" text={t(`proposal.result.${status}`)} />) },
      { key: "reason", label: "proposal.reason_column", cell: (row) => <div className="wraptext">{row.message}</div> },
    ],
    [t],
  );
  const status: FilterField = { kind: "select", label: t("field.status"), options: RESULTS.map((value) => ({ value, label: t(`proposal.result.${value}`) })) };
  return (
    <ListScreen<ItemPlan, PlanOrdering>
      embedded
      definition={definition}
      copy={{ title: "proposal.title", caption: "proposal.tab_not_ordered", searchPlaceholder: "items.search_placeholder", emptyTitle: "proposal.none_unordered" }}
      columns={columns}
      rowName={(row) => row.item_name}
      filterFields={{ status }}
    />
  );
}
