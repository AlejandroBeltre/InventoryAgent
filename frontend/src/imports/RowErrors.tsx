import type React from "react";
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { listImportErrors, type ImportErrorOrdering } from "../api/imports";
import type { ImportJob, ImportRowError } from "../api/types";
import { DataTable, type Column, type Sort } from "../components/DataTable";
import { Pager } from "../components/Pager";
import { useLoad } from "../data/useLoad";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner, LoadingState } from "../shell/States";
import { rowReason } from "./importText";
import { ErrorReportButton } from "./parts";

const SHOWN = 40;

/** The value as found in the file, spaces included. The whole of a long one is in the report. */
function FoundValue({ value }: { value: string }): React.JSX.Element {
  if (value === "") {
    return <span className="muted">{"\u2205"}</span>;
  }
  const long = value.length > SHOWN;
  return (
    <span className="mono asfound" title={long ? value : undefined}>
      {long ? `${value.slice(0, SHOWN)}\u2026` : value}
    </span>
  );
}

const ORDERINGS: Readonly<Record<string, Readonly<Record<Sort["direction"], ImportErrorOrdering>>>> = {
  row: { asc: "row", desc: "-row" },
  column: { asc: "column", desc: "-column" },
};

/** The rejected rows of a job, one line per reason. */
export function RowErrors({ job }: { job: ImportJob }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [sort, setSort] = useState<Sort>({ key: "row", direction: "asc" });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const jobId = job.id;
  const ordering = ORDERINGS[sort.key]?.[sort.direction] ?? "row";

  const { data, error, loading, reload } = useLoad(
    useCallback(
      (signal: AbortSignal) => {
        void language; // the texts from the server follow the language: ask again when it changes
        return listImportErrors({ job: jobId, ordering: [ordering], page, page_size: pageSize }, signal);
      },
      [jobId, ordering, page, pageSize, language],
    ),
  );

  const columns = useMemo<Column<ImportRowError>[]>(
    () => [
      { key: "row", label: "import.col_row", sortable: true, numeric: true, cell: (row) => row.row },
      { key: "column", label: "import.col_column", sortable: true, cell: (row) => (row.column_label === "" ? "\u2014" : row.column_label) },
      { key: "value", label: "import.col_value", cell: (row) => <FoundValue value={row.value} /> },
      { key: "reason", label: "import.col_reason", cell: (row) => <span className="badge badge-danger wrap">{rowReason(t, row)}</span> },
    ],
    [t],
  );

  return (
    <>
      <h3>{t("import.errors_title")}</h3>
      <ErrorReportButton job={job} />
      {error !== null ? (
        <LoadFailedBanner error={error} onRetry={reload} />
      ) : data === null ? (
        <LoadingState />
      ) : (
        <>
          <DataTable
            caption={t("import.errors_title")}
            columns={columns}
            rows={data.results}
            rowKey={(row) => row.id}
            sort={sort}
            onSort={(next) => {
              setSort(next);
              setPage(1);
            }}
            busy={loading}
          />
          <Pager
            page={page}
            pages={Math.max(1, Math.ceil(data.count / pageSize))}
            pageSize={pageSize}
            onPage={setPage}
            onPageSize={(size) => {
              setPageSize(size);
              setPage(1);
            }}
          />
        </>
      )}
    </>
  );
}
