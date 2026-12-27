import type React from "react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import type { ImportEntity, ImportOptions } from "../api/types";
import { ErrorBanner } from "../components/Banner";
import { Icon } from "../components/Icon";
import type { ErrorText } from "../i18n/errorText";
import { formatFileSize, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { Progress, StepHeading } from "./parts";

interface UploadStepProps {
  entity: ImportEntity;
  limits: ImportOptions;
  /** Why the last file was refused, and which one it was. */
  problem: { error: ErrorText; fileName: string } | null;
  onFile: (file: File) => void;
  onBack: () => void;
}

/** Step 2: pick a file. Dropping it is a shortcut, never the only way. */
export function UploadStep({ entity, limits, problem, onFile, onBack }: UploadStepProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const online = useOnline();
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);

  const take = (files: FileList | null): void => {
    const file = files?.[0];
    if (file !== undefined && online) {
      onFile(file);
    }
  };

  return (
    <>
      <StepHeading>
        {t("import.upload_title")} {"\u00B7"} {t(`import.entity.${entity}`)}
      </StepHeading>
      {problem === null ? null : (
        <ErrorBanner error={problem.error}>
          <p className="mono">{problem.fileName}</p>
        </ErrorBanner>
      )}
      <div
        className={over ? "drop over" : "drop"}
        data-testid="drop"
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => {
          setOver(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          take(event.dataTransfer.files);
        }}
      >
        <p>{t("import.drop_label")}</p>
        <button
          type="button"
          className="btn btn-primary"
          aria-disabled={online ? undefined : true}
          aria-describedby="import-accepted"
          onClick={() => {
            if (online) {
              input.current?.click();
            }
          }}
        >
          <Icon name="upload_file" />
          {t("import.choose_file")}
        </button>
        <input
          ref={input}
          type="file"
          hidden
          accept=".csv,.xlsx"
          data-testid="file"
          onChange={(event) => {
            take(event.target.files);
            event.target.value = ""; // the same file can be chosen again after it was fixed
          }}
        />
        <p className="hint" id="import-accepted">
          {t("import.accepted", { maxSize: formatFileSize(limits.max_file_bytes, language), maxRows: formatNumber(limits.max_rows, language) })}
        </p>
      </div>
      <div className="actions">
        <button type="button" className="btn" onClick={onBack}>
          <Icon name="arrow_back" />
          {t("common.back")}
        </button>
      </div>
    </>
  );
}

interface BusyStepProps {
  entity: ImportEntity;
  fileName: string;
  fraction: number | null;
  /** The words next to the bar; they change all the time and are not announced. */
  label: string;
  /** What is happening, announced once per phase. */
  phase: string;
  note?: string;
  children?: React.ReactNode;
  cancelling: boolean;
  onCancel: () => void;
}

/** Step 2 while the file is sent and then checked: one component, so the focus stays on Cancel. */
export function BusyStep({ entity, fileName, fraction, label, phase, note, children, cancelling, onCancel }: BusyStepProps): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <>
      <StepHeading>
        {t("import.upload_title")} {"\u00B7"} {t(`import.entity.${entity}`)}
      </StepHeading>
      <p>
        <strong>{fileName}</strong>
      </p>
      <p className="sr-only" role="status">
        {phase}
      </p>
      <Progress fraction={fraction} label={label} />
      {note === undefined ? null : <p className="hint">{note}</p>}
      {children}
      <div className="actions">
        <button
          type="button"
          className="btn"
          aria-disabled={cancelling ? true : undefined}
          onClick={() => {
            if (!cancelling) {
              onCancel();
            }
          }}
        >
          {t("import.cancel_check")}
        </button>
      </div>
    </>
  );
}
