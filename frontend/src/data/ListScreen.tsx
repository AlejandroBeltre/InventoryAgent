import type { ParseKeys } from "i18next";
import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate } from "react-router";

import { useOnline } from "../api/connectivity";
import { isApiError } from "../api/errors";
import type { Page } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { canEditData } from "../auth/roles";
import { Banner, ErrorBanner } from "../components/Banner";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { DataTable, type Column, type SortDirection } from "../components/DataTable";
import { SelectField, type SelectGroup } from "../components/Field";
import { Icon } from "../components/Icon";
import { Pager } from "../components/Pager";
import { useToast } from "../components/toastContext";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { ForbiddenState, LoadFailedBanner, LoadingState } from "../shell/States";
import { SearchField } from "./SearchField";
import { useListParams } from "./useListParams";
import { useLoad } from "./useLoad";

export interface CatalogRow {
  id: number;
  name: string;
  is_active: boolean;
}

export interface ListQuery<Ordering> {
  search?: string;
  is_active?: boolean;
  unit?: string;
  ordering: Ordering[];
  page: number;
  page_size: number;
}

interface ListScreenProps<Row extends CatalogRow, Ordering> {
  /** "/items": the list; "/items/new" and "/items/12" are its forms. */
  path: string;
  copy: {
    title: ParseKeys;
    create: ParseKeys;
    searchPlaceholder: ParseKeys;
    emptyTitle: ParseKeys;
    emptyBody: ParseKeys;
    deactivateTitle: "items.deactivate_title" | "suppliers.deactivate_title";
    deactivateBody: ParseKeys;
  };
  columns: Column<Row>[];
  /** What to ask the server for each sortable column. The first one is the default. Keep it stable. */
  orderings: Readonly<Record<string, Readonly<Record<SortDirection, Ordering>>>>;
  /** Keep it stable (module level). */
  load: (query: ListQuery<Ordering>, signal: AbortSignal) => Promise<Page<Row>>;
  setActive: (id: number, active: boolean) => Promise<unknown>;
  unitFilter?: { label: string; groups: SelectGroup[] };
  /** Extra action next to "New" on the empty state. */
  emptyAction?: React.ReactNode;
  /** Between the heading and the toolbar. */
  notice?: React.ReactNode;
  footnote?: React.ReactNode;
}

const STATUSES = ["active", "inactive"] as const;

const sortKeysOf = (orderings: object): string[] => Object.keys(orderings);

/** List of catalog records: search, filters, order, pages, deactivate and reactivate (flows.md S2-08). */
export function ListScreen<Row extends CatalogRow, Ordering>(props: ListScreenProps<Row, Ordering>): React.JSX.Element {
  const { path, copy, columns, orderings, load, setActive, unitFilter, emptyAction, notice, footnote } = props;
  const { t } = useTranslation();
  const { state } = useAuth();
  const online = useOnline();
  const navigate = useNavigate();
  const location = useLocation();
  const toast = useToast();
  usePageTitle(copy.title);

  const role = state.user?.role ?? null;
  const canEdit = canEditData(role);
  const [sortKeys] = useState(() => sortKeysOf(orderings));
  const { params, update } = useListParams(sortKeys, STATUSES);
  const { search, status, unit, sort, page, pageSize } = params;
  const ordering = orderings[sort.key]?.[sort.direction];
  if (ordering === undefined) {
    throw new Error(`No ordering for column ${sort.key}`);
  }

  const { data, error, loading, reload } = useLoad(
    useCallback(
      (signal: AbortSignal) =>
        load(
          {
            search: search === "" ? undefined : search,
            is_active: status === "" ? undefined : status === "active",
            unit: unit === "" ? undefined : unit,
            ordering: [ordering],
            page,
            page_size: pageSize,
          },
          signal,
        ),
      [load, search, status, unit, ordering, page, pageSize],
    ),
  );

  // The list got shorter than the page in the URL (a filter, or a record that left it).
  const pageGone = page > 1 && isApiError(error) && error.code === "invalid_page";
  useEffect(() => {
    if (pageGone) {
      update({ page: 1 });
    }
  }, [pageGone, update]);

  // After a save the reader starts at the list heading (flows.md "Focus").
  const heading = useRef<HTMLHeadingElement>(null);
  const arrivedFromSave = (location.state as { saved?: boolean } | null)?.saved === true;
  useEffect(() => {
    if (arrivedFromSave) {
      heading.current?.focus();
    }
  }, [arrivedFromSave]);

  const [cleared, setCleared] = useState(0);
  useEffect(() => {
    if (cleared > 0) {
      document.getElementById("filter-search")?.focus();
    }
  }, [cleared]);

  const [confirming, setConfirming] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const toggle = async (row: Row): Promise<void> => {
    if (busy || failure.blocked || !online) {
      return;
    }
    failure.clear();
    setBusy(true);
    try {
      await setActive(row.id, !row.is_active);
      setConfirming(null);
      toast(row.is_active ? "toast.deactivated" : "toast.reactivated");
      reload();
    } catch (problem) {
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };

  const onSearch = useCallback(
    (next: string): void => {
      update({ search: next });
    },
    [update],
  );

  if (isApiError(error) && error.status === 403) {
    return <ForbiddenState />;
  }

  const filtered = search !== "" || status !== "" || unit !== "";
  const createButton = canEdit ? (
    <button
      type="button"
      className="btn btn-primary"
      aria-disabled={online ? undefined : true}
      onClick={() => {
        if (online) {
          void navigate(`${path}/new`, { state: { list: location.search } });
        }
      }}
    >
      <Icon name="add" />
      {t(copy.create)}
    </button>
  ) : null;
  const isEmpty = error === null && !loading && data !== null && data.count === 0 && !filtered;

  const actions = (row: Row): React.JSX.Element => {
    const open = t(canEdit ? "common.edit" : "common.view");
    const change = t(row.is_active ? "items.deactivate" : "items.reactivate");
    return (
      <>
        <Link className="btn btn-icon btn-quiet" to={`${path}/${row.id}`} state={{ list: location.search }} aria-label={`${open}: ${row.name}`} title={open}>
          <Icon name={canEdit ? "edit" : "visibility"} />
        </Link>
        {canEdit ? (
          <button
            type="button"
            className="btn btn-icon btn-quiet"
            aria-label={`${change}: ${row.name}`}
            title={change}
            aria-disabled={online && !busy ? undefined : true}
            onClick={() => {
              if (!online || busy) {
                return;
              }
              failure.clear();
              if (row.is_active) {
                setConfirming(row);
              } else {
                void toggle(row);
              }
            }}
          >
            <Icon name={row.is_active ? "block" : "check_circle"} />
          </button>
        ) : null}
      </>
    );
  };

  const results = (): React.JSX.Element => {
    if (error !== null && !pageGone) {
      return <LoadFailedBanner error={error} onRetry={reload} />;
    }
    if (data === null) {
      return <LoadingState />;
    }
    if (data.count === 0) {
      return <p role="status">{t("common.no_results")}</p>;
    }
    return (
      <>
        <p role="status" className="muted">
          {t("common.results", { count: data.count })}
        </p>
        <DataTable
          caption={t(copy.title)}
          columns={columns}
          rows={data.results}
          rowKey={(row) => row.id}
          sort={sort}
          onSort={(next) => {
            update({ sort: next });
          }}
          actions={actions}
          busy={loading}
        />
        <Pager
          page={page}
          pages={Math.max(1, Math.ceil(data.count / pageSize))}
          pageSize={pageSize}
          onPage={(next) => {
            update({ page: next });
          }}
          onPageSize={(next) => {
            update({ pageSize: next });
          }}
        />
        {footnote}
      </>
    );
  };

  return (
    <>
      <div className="pagehead">
        <h1 tabIndex={-1} ref={heading}>
          {t(copy.title)}
        </h1>
        {isEmpty ? null : createButton}
      </div>
      <ReadOnlyNotice />
      {notice}
      {confirming === null && failure.error !== null ? <ErrorBanner error={failure.error} /> : null}
      {isEmpty ? (
        <div className="empty">
          <h2>{t(copy.emptyTitle)}</h2>
          <p>{t(canEdit ? copy.emptyBody : "common.empty_read_only")}</p>
          {canEdit ? (
            <div className="actions">
              {createButton}
              {emptyAction}
            </div>
          ) : null}
        </div>
      ) : (
        <>
          <div className="toolbar">
            <SearchField key={cleared} id="filter-search" value={search} placeholder={t(copy.searchPlaceholder)} onSearch={onSearch} />
            <SelectField
              id="filter-status"
              label={t("common.filter_status")}
              value={status}
              emptyLabel={t("common.all")}
              options={[
                { value: "active", label: t("common.active") },
                { value: "inactive", label: t("common.inactive") },
              ]}
              onChange={(next) => {
                update({ status: STATUSES.find((value) => value === next) ?? "" });
              }}
            />
            {unitFilter === undefined ? null : (
              <SelectField
                id="filter-unit"
                label={unitFilter.label}
                value={unit}
                emptyLabel={t("common.all")}
                groups={unitFilter.groups}
                onChange={(next) => {
                  update({ unit: next });
                }}
              />
            )}
            {filtered ? (
              <div className="field">
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    update({ search: "", status: "", unit: "" });
                    setCleared((count) => count + 1);
                  }}
                >
                  <Icon name="filter_alt_off" />
                  {t("common.clear_filters")}
                </button>
              </div>
            ) : null}
          </div>
          {results()}
        </>
      )}
      {confirming === null ? null : (
        <ConfirmDialog
          title={t(copy.deactivateTitle, { name: confirming.name })}
          body={t(copy.deactivateBody)}
          confirmLabel={t("items.deactivate")}
          busy={busy}
          blocked={failure.blocked || !online}
          error={failure.error}
          onConfirm={() => void toggle(confirming)}
          onCancel={() => {
            failure.clear();
            setConfirming(null);
          }}
        />
      )}
    </>
  );
}

/** Tells approvers and viewers why there is nothing to press (flows.md "Hidden vs disabled"). */
export function ReadOnlyNotice(): React.JSX.Element | null {
  const { t } = useTranslation();
  const { state } = useAuth();
  const role = state.user?.role ?? null;
  if (role === null || canEditData(role)) {
    return null;
  }
  return (
    <Banner kind="info">
      <p>{t("common.read_only_notice", { role: t(`role.${role}`) })}</p>
    </Banner>
  );
}

export function StatusPill({ active }: { active: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  return <span className={`badge badge-${active ? "success" : "neutral"}`}>{t(active ? "common.active" : "common.inactive")}</span>;
}
