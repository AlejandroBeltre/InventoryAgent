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
  cell: (row: Row) => React.ReactNode;
}

interface DataTableProps<Row> {
  caption: string;
  columns: Column<Row>[];
  rows: Row[];
  rowKey: (row: Row) => number;
  sort: Sort;
  onSort: (sort: Sort) => void;
  actions: (row: Row) => React.ReactNode;
  busy: boolean;
}

/** Server-sorted table (components.md: data table). */
export function DataTable<Row>(props: DataTableProps<Row>): React.JSX.Element {
  const { caption, columns, rows, rowKey, sort, onSort, actions, busy } = props;
  const { t } = useTranslation();

  const header = (column: Column<Row>): React.JSX.Element => {
    if (column.sortable !== true) {
      return (
        <th scope="col" key={column.key}>
          {t(column.label)}
        </th>
      );
    }
    const direction = sort.key === column.key ? sort.direction : null;
    return (
      <th scope="col" key={column.key} aria-sort={direction === null ? "none" : direction === "asc" ? "ascending" : "descending"}>
        <button
          type="button"
          onClick={() => {
            onSort({ key: column.key, direction: direction === "asc" ? "desc" : "asc" });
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
      <table>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map(header)}
            <th scope="col">
              <span className="sr-only">{t("common.actions")}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)}>
              {columns.map((column) => (
                <td key={column.key}>{column.cell(row)}</td>
              ))}
              <td>
                <div className="rowactions">{actions(row)}</div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
