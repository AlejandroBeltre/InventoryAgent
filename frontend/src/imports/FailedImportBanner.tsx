import type React from "react";
import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { listImports } from "../api/imports";
import type { ImportJob } from "../api/types";
import { Banner, ErrorCodeLine } from "../components/Banner";
import { useLoad } from "../data/useLoad";
import { LoadFailedBanner } from "../shell/States";

export function FailedImportBanner({ job, children }: { job: ImportJob; children?: React.ReactNode }): React.JSX.Element | null {
  const { t } = useTranslation();
  if (job.error === null) {
    return null;
  }
  return (
    <Banner kind="danger" title={t("banner.failed_job_title")}>
      <p>{t("banner.failed_job_body", { file: job.file_name })}</p>
      <ErrorCodeLine code={job.error.code} />
      {children}
    </Banner>
  );
}

/** For the Items screen: the latest import failed (NFR-1). Only for those who can open Import. */
export function LastImportNotice(): React.JSX.Element | null {
  const { t } = useTranslation();
  const latest = useLoad(useCallback((signal: AbortSignal) => listImports({ page: 1, page_size: 1 }, signal), []));
  if (latest.error !== null) {
    return <LoadFailedBanner error={latest.error} onRetry={latest.reload} />;
  }
  const job = latest.data?.results[0];
  return job === undefined ? null : (
    <FailedImportBanner job={job}>
      <p>
        <Link to="/import">{t("import.recent_title")}</Link>
      </p>
    </FailedImportBanner>
  );
}
