import type React from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import type { ImportJobDetail, ImportOptions } from "../api/types";
import { Banner } from "../components/Banner";
import { formatFileSize } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { Stat, StepHeading } from "./parts";
import { Preview } from "./Preview";
import { RowErrors } from "./RowErrors";

interface ReviewStepProps {
  job: ImportJobDetail;
  options: ImportOptions;
  busy: boolean;
  /** Why the last commit or cancel failed. */
  problem: React.ReactNode;
  onCommit: () => void;
  onChooseOther: () => void;
}

/** Step 3: what will be imported and what will not. Nothing is imported before the button is pressed. */
export function ReviewStep({ job, options, busy, problem, onCommit, onChooseOther }: ReviewStepProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const online = useOnline();
  const valid = job.valid_rows ?? 0;
  const invalid = job.invalid_rows ?? 0;
  const total = job.total_rows ?? 0;
  const off = busy || !online;
  const cannotCommit = off || !job.can_commit;
  const columns = options.templates.find((template) => template.entity === job.entity)?.columns ?? [];
  return (
    <>
      <StepHeading>
        {t("import.review_title")} {"\u00B7"} {t(`import.entity.${job.entity}`)}
      </StepHeading>
      <p>{t("import.file_selected", { name: job.file_name, size: formatFileSize(job.file_size, language) })}</p>
      <div className="stats">
        <Stat value={total} text={t("import.summary_total", { count: total })} />
        <Stat value={valid} text={t("import.summary_valid", { count: valid })} />
        <Stat value={invalid} text={t("import.summary_invalid", { count: invalid })} />
      </div>
      <Banner kind={invalid > 0 ? "warning" : "success"} title={invalid > 0 ? t("import.summary_invalid", { count: invalid }) : undefined}>
        <p>{t("import.no_correction")}</p>
        {job.blank_rows > 0 ? <p>{t("import.blank_rows", { count: job.blank_rows })}</p> : null}
      </Banner>
      {job.warnings.length === 0 ? null : (
        <Banner kind="warning">
          {job.warnings.map((warning) => (
            <p key={warning.code}>{warning.message}</p>
          ))}
        </Banner>
      )}
      {invalid > 0 ? <RowErrors job={job} /> : null}
      {valid > 0 ? (
        <Preview rows={job.preview} columns={columns} />
      ) : (
        <div className="block">
          <Banner kind="danger">
            <p>{t("import.no_valid")}</p>
          </Banner>
        </div>
      )}
      {problem}
      <div className="actions">
        <button
          type="button"
          className="btn btn-primary"
          aria-disabled={cannotCommit ? true : undefined}
          onClick={() => {
            if (!cannotCommit) {
              onCommit();
            }
          }}
        >
          {t("import.commit", { count: valid })}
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
      </div>
    </>
  );
}
