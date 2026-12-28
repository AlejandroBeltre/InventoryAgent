import type React from "react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listImports } from "../api/imports";
import type { ImportJob } from "../api/types";
import { DataTable, type Column } from "../components/DataTable";
import { Icon } from "../components/Icon";
import { Pager } from "../components/Pager";
import { useLoad } from "../data/useLoad";
import { formatDateTime, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner, LoadingState } from "../shell/States";
import { FailedImportBanner } from "./FailedImportBanner";
import { isWorking } from "./jobState";
import { JobStatus } from "./parts";
import { STALLED_MS } from "./useImportJob";

const REFRESH_MS = 5000;

/**
 * Every import of the organisation, newest first. `openJob` is the one in the wizard; `version`
 * changes whenever that one does, so the list never contradicts it.
 */
export function RecentImports({ openJob, version }: { openJob: number | null; version: string }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(5);
  const { data, error, loading, reload } = useLoad(
    useCallback(
      (signal: AbortSignal) => {
        void version; // not part of the question, only a reason to ask again
        return listImports({ page, page_size: pageSize }, signal);
      },
      [page, pageSize, version],
    ),
  );

  const working = data?.results.filter(isWorking) ?? [];
  const pace = working.length === 0 ? null : working.every((job) => job.is_stalled) ? STALLED_MS : REFRESH_MS;
  useEffect(() => {
    if (pace === null || loading || error !== null) {
      return undefined;
    }
    const timer = setTimeout(reload, pace);
    return () => {
      clearTimeout(timer);
    };
  }, [pace, loading, error, reload]);

  const columns = useMemo<Column<ImportJob>[]>(
    () => [
      { key: "when", label: "import.col_when", cell: (job) => <span className="nowrap">{formatDateTime(job.created_at, language)}</span> },
      { key: "data", label: "import.col_data", cell: (job) => t(`import.entity.${job.entity}`) },
      { key: "file", label: "import.col_file", cell: (job) => <span className="mono">{job.file_name}</span> },
      { key: "status", label: "import.col_status", cell: (job) => <JobStatus status={job.status} /> },
      { key: "imported", label: "import.col_imported", numeric: true, cell: (job) => formatNumber(job.imported_rows, language) },
      { key: "rejected", label: "import.col_rejected", numeric: true, cell: (job) => (job.invalid_rows === null ? "\u2014" : formatNumber(job.invalid_rows, language)) },
    ],
    [t, language],
  );

  const latest = page === 1 ? data?.results[0] : undefined;
  const view = t("common.view");
  return (
    <section className="block">
      <h2>{t("import.recent_title")}</h2>
      {/* The wizard above already says why the open job failed. */}
      {latest === undefined || latest.id === openJob ? null : <FailedImportBanner job={latest} />}
      {error !== null ? (
        <LoadFailedBanner error={error} onRetry={reload} />
      ) : data === null ? (
        <LoadingState />
      ) : data.count === 0 ? (
        <p className="muted">{t("import.recent_empty")}</p>
      ) : (
        <>
          <DataTable
            caption={t("import.recent_title")}
            columns={columns}
            rows={data.results}
            rowKey={(job) => job.id}
            actions={(job) => (
              <Link className="btn btn-icon btn-quiet" to={`/import?job=${String(job.id)}`} aria-label={`${view}: ${job.file_name}`} title={view}>
                <Icon name="visibility" />
              </Link>
            )}
            busy={false}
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
    </section>
  );
}
