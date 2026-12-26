import type React from "react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router";

import { ApiError, isApiError } from "../api/errors";
import { cancelImport, commitImport, getImportOptions, uploadImport } from "../api/imports";
import type { ImportEntity, ImportJobDetail, ImportOptions } from "../api/types";
import { Banner, ErrorBanner } from "../components/Banner";
import { usePageTitle } from "../components/usePageTitle";
import { useLoad } from "../data/useLoad";
import { describeError } from "../i18n/errorText";
import { formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { ErrorState, LoadFailedBanner, LoadingState, NotFoundState } from "../shell/States";
import { ChooseStep } from "./ChooseStep";
import { jobError, requestError, STATUS_KEYS, uploadError } from "./importText";
import { isWorking, stepOf, type Step } from "./jobState";
import { STEP_HEADING_ID } from "./parts";
import { RecentImports } from "./RecentImports";
import { ResultStep } from "./ResultStep";
import { ReviewStep } from "./ReviewStep";
import { BusyStep, UploadStep } from "./UploadStep";
import { useImportJob } from "./useImportJob";

const STEPS: readonly Step[] = [1, 2, 3, 4];
const STEP_KEYS = { 1: "import.step_1", 2: "import.step_2", 3: "import.step_3", 4: "import.step_4" } as const;
/** From this many rows on, the reader is told that they need not wait. */
const LARGE_FILE_ROWS = 1000;

function Stepper({ step }: { step: Step }): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <ol className="stepper" aria-label={t("import.title")}>
      {STEPS.map((n) => (
        <li key={n} aria-current={n === step ? "step" : undefined} className={n < step ? "done" : undefined}>
          <span className="n" aria-hidden="true">
            {n < step ? "\u2713" : n}
          </span>
          {t(STEP_KEYS[n])}
          {n > step ? null : <span className="sr-only"> ({t(n === step ? "a11y.step_current" : "a11y.step_done")})</span>}
        </li>
      ))}
    </ol>
  );
}

/** What the browser can tell about a file without sending it. The server checks again. */
function localProblem(file: File, limits: ImportOptions): ApiError | null {
  const code = !/\.(csv|xlsx)$/i.test(file.name) ? "wrong_type" : file.size > limits.max_file_bytes ? "file_too_large" : file.size === 0 ? "empty_file" : null;
  return code === null ? null : new ApiError({ status: 0, code, detail: "" });
}

/** The wizard before there is a job. Once the file is uploaded the job in the URL says everything. */
interface Draft {
  step: 1 | 2;
  entity: ImportEntity;
  sending: { fileName: string; fraction: number } | null;
  refused: { fileName: string; error: unknown } | null;
}

/** /import, and /import?job=12 for one import: a reload, Back or a link shows the same (flows.md S2-09). */
export function ImportPage(): React.JSX.Element {
  const [params] = useSearchParams();
  const raw = params.get("job");
  if (raw !== null && !/^[1-9]\d{0,14}$/.test(raw)) {
    return <NotFoundState />;
  }
  return <Wizard jobId={raw === null ? null : Number(raw)} />;
}

function Wizard({ jobId }: { jobId: number | null }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [, setParams] = useSearchParams();
  usePageTitle("import.title");

  const [draft, setDraft] = useState<Draft>({ step: 1, entity: "items", sending: null, refused: null });
  const sender = useRef<AbortController | null>(null);
  const { job, error: jobProblem, refresh, adopt } = useImportJob(jobId);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<{ job: string; error: unknown } | null>(null);
  const options = useLoad(
    useCallback(
      (signal: AbortSignal) => {
        void language; // the column names follow the language
        return getImportOptions(signal);
      },
      [language],
    ),
  );

  // A job took over: the draft is done, and leaving the job starts at step 1.
  const [seen, setSeen] = useState(jobId);
  if (jobId !== seen) {
    setSeen(jobId);
    if (jobId !== null) {
      setDraft((current) => ({ ...current, step: 1, sending: null, refused: null }));
    }
  }
  useEffect(() => {
    if (jobId !== null) {
      sender.current?.abort(); // another job was opened during the upload
    }
  }, [jobId]);
  useEffect(
    () => () => {
      sender.current?.abort(); // the page was left
    },
    [],
  );

  const step: Step | null = jobId === null ? draft.step : job === null ? null : stepOf(job);
  const working = jobId === null ? draft.sending !== null : job !== null && isWorking(job);

  // The focus follows the step, also when the control that had it is gone (upload started or refused).
  // Before the paint, so nobody sees or uses the new step while the focus is nowhere.
  const place = step === null ? null : step === 2 && working ? "2-busy" : String(step);
  const lastPlace = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (place === null) {
      return;
    }
    if (lastPlace.current !== null && lastPlace.current !== place) {
      document.getElementById(STEP_HEADING_ID)?.focus();
    }
    lastPlace.current = place;
  }, [place]);

  const leaveJob = (next: 1 | 2, entity: ImportEntity): void => {
    setDraft({ step: next, entity, sending: null, refused: null });
    setParams({});
  };

  const send = async (entity: ImportEntity, file: File, limits: ImportOptions): Promise<void> => {
    if (jobId !== null) {
      leaveJob(2, entity);
    }
    const refuse = (error: unknown): void => {
      setDraft({ step: 2, entity, sending: null, refused: { fileName: file.name, error } });
    };
    const problem = localProblem(file, limits);
    if (problem !== null) {
      refuse(problem);
      return;
    }
    const controller = new AbortController();
    sender.current = controller;
    setDraft({ step: 2, entity, sending: { fileName: file.name, fraction: 0 }, refused: null });
    try {
      const created = await uploadImport(
        entity,
        file,
        (fraction) => {
          if (!controller.signal.aborted) {
            setDraft((current) => ({ ...current, sending: { fileName: file.name, fraction } }));
          }
        },
        controller.signal,
      );
      if (!controller.signal.aborted) {
        adopt(created);
        setParams({ job: String(created.id) });
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        refuse(error);
      }
    }
  };

  const state = job === null ? "" : `${String(job.id)}:${job.status}`;
  const act = async (request: () => Promise<ImportJobDetail>, done: (job: ImportJobDetail) => void): Promise<void> => {
    if (busy) {
      return;
    }
    setBusy(true);
    setFailure(null);
    try {
      done(await request());
    } catch (error) {
      setFailure({ job: state, error });
      refresh(); // it may have worked all the same (a lost answer), or someone else was faster
    } finally {
      setBusy(false);
    }
  };
  const commit = (current: ImportJobDetail): void => {
    void act(() => commitImport(current.id), adopt);
  };
  const cancel = (current: ImportJobDetail): void => {
    void act(
      () => cancelImport(current.id),
      () => {
        leaveJob(2, current.entity);
      },
    );
  };
  // Only while the job is still in the state in which the request failed.
  const problem = failure === null || failure.job !== state ? null : <ErrorBanner error={requestError(t, failure.error)} />;

  const upload = (entity: ImportEntity, refused: React.ComponentProps<typeof UploadStep>["problem"], limits: ImportOptions): React.JSX.Element => (
    <UploadStep
      entity={entity}
      limits={limits}
      problem={refused}
      onFile={(file) => void send(entity, file, limits)}
      onBack={() => {
        leaveJob(1, entity);
      }}
    />
  );

  const body = (limits: ImportOptions): React.JSX.Element => {
    if (jobId === null) {
      const { entity, sending, refused } = draft;
      if (draft.step === 1) {
        return (
          <ChooseStep
            entity={entity}
            onEntity={(next) => {
              setDraft({ ...draft, entity: next });
            }}
            onNext={() => {
              setDraft({ ...draft, step: 2 });
            }}
          />
        );
      }
      if (sending !== null) {
        const percent = Math.round(sending.fraction * 100);
        return (
          <BusyStep
            entity={entity}
            fileName={sending.fileName}
            fraction={sending.fraction}
            label={t("import.uploading", { name: sending.fileName, percent })}
            phase={t("common.loading")}
            cancelling={false}
            onCancel={() => {
              sender.current?.abort();
              setDraft({ ...draft, sending: null });
            }}
          />
        );
      }
      return upload(entity, refused === null ? null : { fileName: refused.fileName, error: uploadError(t, language, refused.error, limits) }, limits);
    }
    if (job === null) {
      return jobProblem === null ? <LoadingState /> : <LoadFailedBanner error={jobProblem} onRetry={refresh} />;
    }
    switch (stepOf(job)) {
      case 3:
        return (
          <ReviewStep
            job={job}
            options={limits}
            busy={busy}
            problem={problem}
            onCommit={() => {
              commit(job);
            }}
            onChooseOther={() => {
              cancel(job);
            }}
          />
        );
      case 4:
        return (
          <ResultStep
            job={job}
            busy={busy}
            problem={problem}
            onRetry={() => {
              commit(job);
            }}
            onChooseOther={() => {
              cancel(job);
            }}
            onNew={() => {
              leaveJob(1, job.entity);
            }}
          />
        );
      default: {
        const refused = jobError(t, language, job);
        if (refused !== null) {
          return upload(job.entity, { fileName: job.file_name, error: refused }, limits);
        }
        const total = job.total_rows;
        const phase = t(STATUS_KEYS[job.status]);
        return (
          <BusyStep
            entity={job.entity}
            fileName={job.file_name}
            fraction={total === null || total === 0 ? null : job.rows_checked / total}
            label={total === null ? phase : t("import.checking", { done: formatNumber(job.rows_checked, language), total: formatNumber(total, language) })}
            phase={phase}
            note={total !== null && total > LARGE_FILE_ROWS ? t("import.large_file_note") : undefined}
            cancelling={busy}
            onCancel={() => {
              cancel(job);
            }}
          >
            {problem}
          </BusyStep>
        );
      }
    }
  };

  if (isApiError(jobProblem) && (jobProblem.status === 403 || jobProblem.status === 404)) {
    return <ErrorState error={jobProblem} />;
  }
  return (
    <>
      <h1>{t("import.title")}</h1>
      {step === null ? null : <Stepper step={step} />}
      <div className="card">
        {/* The answer on screen is an old one: say so, and keep asking. */}
        {job !== null && jobProblem !== null ? (
          <ErrorBanner error={describeError(t, jobProblem)}>
            <p>
              <button type="button" className="btn" onClick={refresh}>
                {t("common.retry")}
              </button>
            </p>
          </ErrorBanner>
        ) : null}
        {job?.is_stalled === true ? (
          <Banner kind="warning">
            <p>{t("import.stalled")}</p>
            <p>
              <button type="button" className="btn" onClick={refresh}>
                {t("common.retry")}
              </button>
            </p>
          </Banner>
        ) : null}
        {options.error !== null ? (
          <LoadFailedBanner error={options.error} onRetry={options.reload} />
        ) : options.data === null ? (
          <LoadingState />
        ) : (
          body(options.data)
        )}
      </div>
      <RecentImports openJob={jobId} version={`${String(jobId)}/${state}`} />
    </>
  );
}
