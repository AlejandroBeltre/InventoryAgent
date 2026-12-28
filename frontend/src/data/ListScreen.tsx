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
import { Banner } from "../components/Banner";
import { DataTable, type Column, type SortDirection } from "../components/DataTable";
import { DateField, SelectField, type SelectGroup, type SelectOption } from "../components/Field";
import { Icon } from "../components/Icon";
import { Pager } from "../components/Pager";
import { usePageTitle } from "../components/usePageTitle";
import { ForbiddenState, LoadFailedBanner, LoadingState } from "../shell/States";
import { SearchField } from "./SearchField";
import { useListParams, type FilterSpec, type ListSpec } from "./useListParams";
import { useLoad } from "./useLoad";

export interface ListQuery<Ordering> {
  search?: string;
  /** Values of the filters in use, by name. */
  filters: Readonly<Record<string, string | undefined>>;
  ordering: Ordering[];
  page: number;
  page_size: number;
}

/** The parts of a list that never change. Define it once per screen, at module level. */
export interface ListDefinition<Row, Ordering> {
  /** "/items": "/items/new" and "/items/12" are its forms. */
  path: string;
  /** What to ask the server for each sortable column. The first one is the default. */
  orderings: Readonly<Record<string, Readonly<Record<SortDirection, Ordering>>>>;
  defaultDirection?: SortDirection;
  filters?: readonly FilterSpec[];
  fixed?: ListSpec["fixed"];
  load: (query: ListQuery<Ordering>, signal: AbortSignal) => Promise<Page<Row>>;
}

/** How a filter of the definition looks. A filter without a field has no choices yet (still loading). */
export type FilterField = { label: string } & ({ kind: "date" } | { kind: "select"; options?: SelectOption[]; groups?: SelectGroup[] });

interface ListScreenProps<Row extends { id: number }, Ordering> {
  definition: ListDefinition<Row, Ordering>;
  copy: {
    title: ParseKeys;
    /** Name of the table when the page title is not it (tabs). */
    caption?: ParseKeys;
    /** Left out for a list without forms: no "New" button and no row actions. */
    create?: ParseKeys;
    /** Left out for a list without a toolbar. */
    searchPlaceholder?: ParseKeys;
    emptyTitle: ParseKeys;
    /** Left out when the title says it all. */
    emptyBody?: ParseKeys;
    /** For those who cannot edit. By default it tells them to ask someone who can. */
    emptyReadOnly?: ParseKeys;
  };
  columns: Column<Row>[];
  rowName: (row: Row) => string;
  filterFields?: Readonly<Record<string, FilterField | undefined>>;
  /** The button of a row in a list without forms (no `copy.create`). */
  rowAction?: (row: Row) => React.ReactNode;
  rowClass?: (row: Row) => string | undefined;
  /** Above the toolbar: another way to set a filter of the definition. */
  filterTiles?: (filters: Readonly<Record<string, string>>, setFilter: (name: string, value: string) => void) => React.ReactNode;
  /** Asks the server again when it changes: something outside the list made its rows old. */
  dataVersion?: number;
  /** A hook with more row buttons for those who may edit, after Edit. `reload` asks the server again. Never change it. */
  useRowButtons?: (reload: () => void) => { button: (row: Row) => React.ReactNode; feedback: React.ReactNode };
  /** Extra action next to "New" on the empty state. */
  emptyAction?: React.ReactNode;
  /** Between the heading and the toolbar. */
  notice?: React.ReactNode;
  footnote?: React.ReactNode;
  /** Inside a tab: the page around it has the heading and the read-only notice. */
  embedded?: boolean;
}

const NO_FILTERS: readonly FilterSpec[] = [];
const useNoButtons = (): { button: () => null; feedback: null } => ({ button: () => null, feedback: null });

/** List of records: search, filters, order and pages, all in the URL (flows.md S2-08). */
export function ListScreen<Row extends { id: number }, Ordering>(props: ListScreenProps<Row, Ordering>): React.JSX.Element {
  const { definition, copy, columns, rowName, filterFields, rowAction, rowClass, filterTiles, dataVersion, useRowButtons = useNoButtons, emptyAction, notice, footnote, embedded = false } = props;
  const { path, orderings, load } = definition;
  const { t } = useTranslation();
  const { state } = useAuth();
  const online = useOnline();
  const navigate = useNavigate();
  const location = useLocation();

  const canEdit = canEditData(state.user?.role ?? null);
  const [spec] = useState<ListSpec>(() => ({
    sortKeys: Object.keys(orderings),
    defaultDirection: definition.defaultDirection ?? "asc",
    filters: definition.filters ?? NO_FILTERS,
    fixed: definition.fixed,
  }));
  const { params, update } = useListParams(spec);
  const { search, filters, sort, page, pageSize } = params;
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
            filters: Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== "")),
            ordering: [ordering],
            page,
            page_size: pageSize,
          },
          signal,
        ),
      [load, search, filters, ordering, page, pageSize],
    ),
  );
  const extra = useRowButtons(reload);

  const shownVersion = useRef(dataVersion);
  useEffect(() => {
    if (shownVersion.current !== dataVersion) {
      shownVersion.current = dataVersion;
      reload();
    }
  }, [dataVersion, reload]);

  // The list got shorter than the page in the URL (a filter, or a record that left it).
  const pageGone = page > 1 && isApiError(error) && error.code === "invalid_page";
  useEffect(() => {
    if (pageGone) {
      update({ page: 1 });
    }
  }, [pageGone, update]);

  const [cleared, setCleared] = useState(0);
  useEffect(() => {
    if (cleared > 0) {
      document.getElementById("filter-search")?.focus();
    }
  }, [cleared]);

  const onSearch = useCallback(
    (next: string): void => {
      update({ search: next });
    },
    [update],
  );

  if (isApiError(error) && error.status === 403) {
    return <ForbiddenState />;
  }

  const filtered = search !== "" || Object.values(filters).some((value) => value !== "");
  const createButton =
    canEdit && copy.create !== undefined ? (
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
    return (
      <>
        <Link className="btn btn-icon btn-quiet" to={`${path}/${row.id}`} state={{ list: location.search }} aria-label={`${open}: ${rowName(row)}`} title={open}>
          <Icon name={canEdit ? "edit" : "visibility"} />
        </Link>
        {canEdit ? extra.button(row) : null}
      </>
    );
  };

  const setFilter = (name: string, value: string): void => {
    update({ filters: { ...filters, [name]: value } });
  };

  const toolbar =
    copy.searchPlaceholder === undefined ? null : (
      <div className="toolbar">
        <SearchField key={`search-${String(cleared)}`} id="filter-search" value={search} placeholder={t(copy.searchPlaceholder)} onSearch={onSearch} />
        {spec.filters.map(({ name }) => {
          const field = filterFields?.[name];
          const value = filters[name] ?? "";
          if (field === undefined) {
            return null;
          }
          return field.kind === "date" ? (
            <DateFilter key={`${name}-${String(cleared)}`} id={`filter-${name}`} label={field.label} value={value} onChange={(next) => { setFilter(name, next); }} />
          ) : (
            <SelectField
              key={name}
              id={`filter-${name}`}
              label={field.label}
              value={value}
              emptyLabel={t("common.all")}
              options={field.options}
              groups={field.groups}
              onChange={(next) => { setFilter(name, next); }}
            />
          );
        })}
        {filtered ? (
          <div className="field">
            <button
              type="button"
              className="btn"
              onClick={() => {
                update({ search: "", filters: {} });
                setCleared((count) => count + 1);
              }}
            >
              <Icon name="filter_alt_off" />
              {t("common.clear_filters")}
            </button>
          </div>
        ) : null}
      </div>
    );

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
          caption={t(copy.caption ?? copy.title)}
          columns={columns}
          rows={data.results}
          rowKey={(row) => row.id}
          sort={sort}
          onSort={(next) => {
            update({ sort: next });
          }}
          actions={copy.create === undefined ? rowAction : actions}
          rowClass={rowClass}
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

  const body = (
    <>
      {extra.feedback}
      {isEmpty ? (
        <div className="empty">
          <h2>{t(copy.emptyTitle)}</h2>
          {copy.emptyBody === undefined ? null : <p>{t(canEdit ? copy.emptyBody : (copy.emptyReadOnly ?? "common.empty_read_only"))}</p>}
          {createButton === null ? null : (
            <div className="actions">
              {createButton}
              {emptyAction}
            </div>
          )}
        </div>
      ) : (
        <>
          {!embedded || createButton === null ? null : <p>{createButton}</p>}
          {filterTiles?.(filters, setFilter)}
          {toolbar}
          {results()}
        </>
      )}
    </>
  );

  if (embedded) {
    return (
      <>
        {notice}
        {body}
      </>
    );
  }
  return (
    <>
      <ListHeading titleKey={copy.title}>{isEmpty ? null : createButton}</ListHeading>
      <ReadOnlyNotice />
      {notice}
      {body}
    </>
  );
}

/** Heading of a list page. After a save the reader starts here (flows.md "Focus"). */
export function ListHeading({ titleKey, children }: { titleKey: ParseKeys; children?: React.ReactNode }): React.JSX.Element {
  const { t } = useTranslation();
  const location = useLocation();
  const heading = useRef<HTMLHeadingElement>(null);
  const arrivedFromSave = (location.state as { saved?: boolean } | null)?.saved === true;
  usePageTitle(titleKey);
  useEffect(() => {
    if (arrivedFromSave) {
      heading.current?.focus();
    }
  }, [arrivedFromSave]);
  return (
    <div className="pagehead">
      <h1 tabIndex={-1} ref={heading}>
        {t(titleKey)}
      </h1>
      {children}
    </div>
  );
}

/** While a year is typed the browser already reports 0002-12-26: only a plausible date filters. */
const isPlausibleDate = (value: string): boolean => value === "" || value >= "1900";

function DateFilter({ id, label, value, onChange }: { id: string; label: string; value: string; onChange: (value: string) => void }): React.JSX.Element {
  const [text, setText] = useState(value);
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    setText(value); // changed here or from outside (a nav link, Back): the box follows
  }
  return (
    <DateField
      id={id}
      label={label}
      value={text}
      onChange={(next) => {
        setText(next);
        if (isPlausibleDate(next) && next !== value) {
          onChange(next);
        }
      }}
    />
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
