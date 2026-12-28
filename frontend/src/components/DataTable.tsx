import type { ParseKeys } from "i18next";
import type React from "react";
import { useTranslation } from "react-i18next";

import { Icon } from "./Icon";

export type SortDirection = "asc" | "desc";

export interface Sort {
  key: string;
  direction: SortDirection;
}

export interface Column<Row> {
  key: string;
  label: ParseKeys;
  /** The server can order by this column. */
  sortable?: boolean;
  /** Right-aligned with tabular figures. */
  numeric?: boolean;
  cell: (row: Row) => React.ReactNode;
}

interface DataTableProps<Row> {
  caption: string;
  columns: Column<Row>[];
  rows: Row[];
  rowKey: (row: Row) => number;
  /** Left out when no column is sortable. */
  sort?: Sort;
  onSort?: (sort: Sort) => void;
  /** Left out when a row has nothing to press. */
  actions?: (row: Row) => React.ReactNode;
  /** Marks a whole row, such as one without data. The cells say why in words. */
  rowClass?: (row: Row) => string | undefined;
  busy: boolean;
}

/** A table with more columns than this gets tighter cells, so that it fits a 1280 px screen (S2-43). */
const MANY_COLUMNS = 6;

/** Server-sorted table (components.md: data table). */
export function DataTable<Row>(props: DataTableProps<Row>): React.JSX.Element {
  const { caption, columns, rows, rowKey, sort, onSort, actions, rowClass, busy } = props;
  const { t } = useTranslation();

  const header = (column: Column<Row>): React.JSX.Element => {
    const align = column.numeric === true ? "num" : undefined;
    if (column.sortable !== true) {
      return (
        <th scope="col" key={column.key} className={align}>
          {t(column.label)}
        </th>
      );
    }
    const direction = sort?.key === column.key ? sort.direction : null;
    return (
      <th scope="col" key={column.key} className={align} aria-sort={direction === null ? "none" : direction === "asc" ? "ascending" : "descending"}>
        <button
          type="button"
          onClick={() => {
            onSort?.({ key: column.key, direction: direction === "asc" ? "desc" : "asc" });
          }}
        >
          {t(column.label)}
          <Icon name={direction === null ? "swap_vert" : direction === "asc" ? "arrow_upward" : "arrow_downward"} />
        </button>
      </th>
    );
  };

  return (
    <div className="tablewrap" tabIndex={0} role="region" aria-label={caption} aria-busy={busy ? true : undefined}>
      <table className={columns.length > MANY_COLUMNS ? "many" : undefined}>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map(header)}
            {actions === undefined ? null : (
              <th scope="col">
                <span className="sr-only">{t("common.actions")}</span>
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)} className={rowClass?.(row)}>
              {columns.map((column) => (
                <td key={column.key} className={column.numeric === true ? "num" : undefined}>{column.cell(row)}</td>
              ))}
              {actions === undefined ? null : (
                <td>
                  <div className="rowactions">{actions(row)}</div>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
