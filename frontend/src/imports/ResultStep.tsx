import type React from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useOnline } from "../api/connectivity";
import type { ImportJob } from "../api/types";
import { Banner, ErrorCodeLine } from "../components/Banner";
import { useLanguage } from "../i18n/useLanguage";
import { ENTITY_PATHS, jobError, STATUS_KEYS } from "./importText";
import { isWorking } from "./jobState";
import { ErrorReportButton, JobStatus, Progress, Stat, StepHeading } from "./parts";

interface ResultStepProps {
  job: ImportJob;
  busy: boolean;
  /** Why the last retry could not start. */
  problem: React.ReactNode;
  onRetry: () => void;
  /** Drop a failed import that could be retried: its file holds one of the few open places. */
  onChooseOther: () => void;
  onNew: () => void;
}

/** Step 4: the import while it runs, and how it ended. */
export function ResultStep({ job, busy, problem, onRetry, onChooseOther, onNew }: ResultStepProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const online = useOnline();
  const entity = t(`import.entity.${job.entity}`);

  if (isWorking(job)) {
    return (
      <>
        <StepHeading>{t("import.committing")}</StepHeading>
        <p>
          <JobStatus status={job.status} /> <span className="mono">{job.file_name}</span>
        </p>
        <p className="sr-only" role="status">
          {t(STATUS_KEYS[job.status])}
        </p>
        <Progress fraction={null} label={t("import.committing")} />
        <p className="hint">{t("import.leave_note")}</p>
      </>
    );
  }

  const heading = (
    <>
      <StepHeading>
        {t("import.step_4")} {"\u00B7"} {entity}
      </StepHeading>
      <p>
        <JobStatus status={job.status} /> <span className="mono">{job.file_name}</span>
      </p>
    </>
  );
  const startNew = (
    <button type="button" className="btn" onClick={onNew}>
      {t("import.start_new")}
    </button>
  );

  const error = jobError(t, language, job);
  if (error !== null) {
    const off = busy || !online;
    return (
      <>
        {heading}
        <Banner kind="danger" title={t("import.result_failed")}>
          <p>{job.can_commit && job.error?.code === "job_failed" ? t("import.result_failed_body") : error.text}</p>
          <ErrorCodeLine code={error.code} requestId={error.requestId} />
        </Banner>
        {problem}
        <div className="actions">
          {job.can_commit ? (
            <>
              <button
                type="button"
                className="btn btn-primary"
                aria-disabled={off ? true : undefined}
                onClick={() => {
                  if (!off) {
                    onRetry();
                  }
                }}
              >
                {t("common.retry")}
              </button>
              <button
                type="button"
                className="btn"
                aria-disabled={off ? true : undefined}
                onClick={() => {
                  if (!off) {
                    onChooseOther();
                  }
                }}
              >
                {t("import.choose_other")}
              </button>
            </>
          ) : null}
          {startNew}
        </div>
      </>
    );
  }

  if (job.status === "cancelled" || job.status === "expired") {
    return (
      <>
        {heading}
        <div className="actions">{startNew}</div>
      </>
    );
  }

  const rejected = job.invalid_rows ?? 0;
  return (
    <>
      {heading}
      <Banner kind={rejected > 0 ? "warning" : "success"} title={t(rejected > 0 ? "import.result_partial" : "import.result_ok")} />
      <div className="stats">
        <Stat value={job.imported_rows} text={t("import.result_imported", { count: job.imported_rows })} />
        <Stat value={rejected} text={t("import.result_rejected", { count: rejected })} />
      </div>
      {rejected > 0 ? <ErrorReportButton job={job} /> : null}
      <div className="actions">
        <Link className="btn btn-primary" to={ENTITY_PATHS[job.entity]}>
          {t("import.go_to_data", { entity })}
        </Link>
        {startNew}
      </div>
    </>
  );
}
