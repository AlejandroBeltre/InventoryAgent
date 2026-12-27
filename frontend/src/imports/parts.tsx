import type React from "react";
import { useTranslation } from "react-i18next";

import { downloadErrorReport } from "../api/imports";
import type { ImportJob, ImportStatus } from "../api/types";
import { ErrorBanner } from "../components/Banner";
import { formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { DownloadButton } from "./DownloadButton";
import { STATUS_KEYS } from "./importText";
import { useDownload } from "./useDownload";

export const STEP_HEADING_ID = "import-step";

/** Heading of the current step. The focus moves here when the step changes. */
export function StepHeading({ children }: { children: React.ReactNode }): React.JSX.Element {
  return (
    <h2 id={STEP_HEADING_ID} tabIndex={-1}>
      {children}
    </h2>
  );
}

const STATUS_KIND: Readonly<Record<ImportStatus, "success" | "warning" | "danger" | "info" | "neutral">> = {
  check_queued: "info",
  checking: "info",
  ready: "warning",
  queued: "info",
  running: "info",
  succeeded: "success",
  completed_with_rejections: "warning",
  failed: "danger",
  cancelled: "neutral",
  expired: "neutral",
};

export function JobStatus({ status }: { status: ImportStatus }): React.JSX.Element {
  const { t } = useTranslation();
  return <span className={`badge badge-${STATUS_KIND[status]}`}>{t(STATUS_KEYS[status])}</span>;
}

/** A big number over its words. `text` is the whole sentence, which starts with the number. */
export function Stat({ value, text }: { value: number; text: string }): React.JSX.Element {
  const { language } = useLanguage();
  return (
    <div className="stat">
      <b>{formatNumber(value, language)}</b> {text.replace(/^[\d.,\s]+/, "")}
    </div>
  );
}

/** `fraction` from 0 to 1, or null when nobody can say how far it is. */
export function Progress({ fraction, label }: { fraction: number | null; label: string }): React.JSX.Element {
  const { t } = useTranslation();
  const percent = fraction === null ? undefined : Math.round(fraction * 100);
  return (
    <>
      <div role="progressbar" aria-label={t("a11y.progress")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <progress max={100} value={percent} aria-hidden="true" />
      </div>
      <p className="muted">{label}</p>
    </>
  );
}

export function ErrorReportButton({ job }: { job: ImportJob }): React.JSX.Element {
  const { t } = useTranslation();
  const download = useDownload();
  return (
    <>
      <p>
        <DownloadButton download={download} label={t("import.download_errors")} get={() => downloadErrorReport(job.id)} fileName={`import-${String(job.id)}-errors.csv`} />
      </p>
      {download.failure.error === null ? null : <ErrorBanner error={download.failure.error} />}
    </>
  );
}
