import { QRCodeSVG } from "qrcode.react";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { isApiError } from "../api/errors";
import type { MfaPending } from "../api/types";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import { CheckboxField, PasswordField } from "../components/Field";
import { Icon } from "../components/Icon";
import { StepUpDialog } from "../components/StepUpDialog";
import { useToast } from "../components/toastContext";
import { useFailure } from "../components/useFailure";
import { copyText } from "./copyText";
import { DigitsInput } from "./DigitsInput";
import { LinkProblem } from "./LinkProblem";
import { RecoveryCodes } from "./RecoveryCodes";

// The four steps shared by the first setup and the replacement of an authenticator
// (login-mfa.html, views `enrol_*` and `replace_*`). The password, setup key and recovery codes
// are component state only: they are gone when the step or the page is left.

type Step = "intro" | "scan" | "confirm" | "codes";
const STEPS: readonly Step[] = ["intro", "scan", "confirm", "codes"];
const CODE_LENGTH = 6;

/** Answers that end the flow: the screen changes instead of showing a message in the form. */
const STOP_CODES = [
  "mfa_enrolment_link_required",
  "mfa_enrolment_link_invalid",
  "mfa_challenge_expired",
  "mfa_challenge_invalid",
  "mfa_no_pending_replacement",
] as const;
type StopCode = (typeof STOP_CODES)[number];

function stopCodeOf(error: unknown): StopCode | null {
  return isApiError(error) ? (STOP_CODES.find((code) => code === error.code) ?? null) : null;
}

interface SetupFlowProps {
  kind: "enrol" | "replace";
  /** Signed-in members type their password again; a stopped login has just checked it. */
  askPassword: boolean;
  /** Runs on the challenge of a stopped login: any 401 means that sign-in step is over. */
  onChallenge?: boolean;
  begin: (password: string) => Promise<MfaPending>;
  /** Answers with the recovery codes. */
  confirm: (code: string) => Promise<string[]>;
  onDone: () => void;
  cancelLabel: string;
  onCancel: () => void;
  /** Leaves the "link required" and "link invalid" screens. */
  linkProblemLabel: string;
  onLinkProblem: () => void;
  /** The stopped login expired. */
  onSignInAgain: () => void;
}

function Stepper({ step }: { step: Step }): React.JSX.Element {
  const { t } = useTranslation();
  const now = STEPS.indexOf(step);
  return (
    <ol className="stepper" aria-label={t("mfa.enrol_title")}>
      {STEPS.map((name, index) => (
        <li key={name} aria-current={index === now ? "step" : undefined} className={index < now ? "done" : undefined}>
          <span className="n" aria-hidden="true">
            {index < now ? "\u2713" : index + 1}
          </span>
          {t(`mfa.enrol_step_${name}`)}
          {index > now ? null : <span className="sr-only"> ({t(index === now ? "a11y.step_current" : "a11y.step_done")})</span>}
        </li>
      ))}
    </ol>
  );
}

function SetupKey({ pending }: { pending: MfaPending }): React.JSX.Element {
  const { t } = useTranslation();
  const toast = useToast();
  const keyRef = useRef<HTMLSpanElement>(null);
  return (
    <>
      <QRCodeSVG className="qr" value={pending.otpauth_uri} size={216} marginSize={2} level="L" role="img" aria-label={t("mfa.qr_alt")} bgColor="#FFFFFF" fgColor="#121722" />
      <p className="center">
        <span className="muted">{t("mfa.secret_label")}</span>
        <br />
        <span className="secret" ref={keyRef}>
          {pending.secret.replace(/(.{4})(?=.)/g, "$1 ")}
        </span>
      </p>
      <div className="actions authcenter">
        <button
          type="button"
          className="btn"
          onClick={() => {
            void copyText(pending.secret, keyRef.current).then((copied) => {
              if (copied) {
                toast("mfa.copied");
              }
            });
          }}
        >
          <Icon name="content_copy" />
          {t("mfa.copy_secret")}
        </button>
      </div>
      <p className="hint center">{t("mfa.secret_warning")}</p>
      <details>
        <summary>{t("mfa.show_uri")}</summary>
        <p className="muted">{t("mfa.uri_label")}</p>
        <p className="mono otpauth">{pending.otpauth_uri}</p>
      </details>
    </>
  );
}

export function SetupFlow(props: SetupFlowProps): React.JSX.Element {
  const { kind, askPassword, onChallenge, begin, confirm, onDone, cancelLabel, onCancel, linkProblemLabel, onLinkProblem, onSignInAgain } = props;
  const { t } = useTranslation();
  const replacing = kind === "replace";
  const [step, setStep] = useState<Step>("intro");
  const [stopped, setStopped] = useState<StopCode | null>(null);
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [pending, setPending] = useState<MfaPending | null>(null);
  const [code, setCode] = useState("");
  /** Changes to empty the six boxes. */
  const [attempt, setAttempt] = useState(0);
  const [codes, setCodes] = useState<string[]>([]);
  const [saved, setSaved] = useState(false);
  const [savedError, setSavedError] = useState(false);
  const [askStepUp, setAskStepUp] = useState(false);
  const [busy, setBusy] = useState(false);
  const running = useRef(false); // the sixth digit and Enter can both submit before a render
  const failure = useFailure();
  const { error, blocked, version } = failure;
  const headingRef = useRef<HTMLHeadingElement>(null);
  const bannerRef = useRef<HTMLDivElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const shownStep = useRef<Step>("intro");

  useEffect(() => {
    if (shownStep.current !== step) {
      shownStep.current = step;
      if (step !== "confirm") {
        headingRef.current?.focus(); // the confirm step focuses its first box
      }
    }
  }, [step]);
  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);

  const run = async (work: () => Promise<void>, onError: (problem: unknown) => void): Promise<void> => {
    if (running.current || blocked) {
      return;
    }
    running.current = true;
    failure.clear();
    setBusy(true);
    try {
      await work();
    } catch (problem) {
      const over = onChallenge === true && isApiError(problem) && problem.status === 401;
      const stop = stopCodeOf(problem) ?? (over ? "mfa_challenge_expired" : null);
      if (stop === null) {
        onError(problem);
      } else {
        setPending(null);
        setPassword("");
        setStopped(stop);
      }
    } finally {
      running.current = false;
      setBusy(false);
    }
  };

  const start = async (): Promise<void> => {
    if (askPassword && password === "") {
      setPasswordError(t("val.required"));
      passwordRef.current?.focus();
      return;
    }
    setPasswordError(null);
    await run(
      async () => {
        setPending(await begin(password));
        setPassword("");
        setCode("");
        setStep("scan");
      },
      (problem) => {
        if (isApiError(problem) && problem.code === "step_up_required") {
          setAskStepUp(true); // the proof went stale; the password typed here is kept
          return;
        }
        setPassword("");
        if (isApiError(problem) && problem.code === "current_password_incorrect") {
          setPasswordError(t("err.password_incorrect"));
          passwordRef.current?.focus();
        } else {
          failure.set(problem);
        }
      },
    );
  };

  const verify = (typed: string): void => {
    if (typed.length < CODE_LENGTH) {
      return;
    }
    void run(
      async () => {
        setCodes(await confirm(typed));
        setPending(null);
        setStep("codes");
      },
      (problem) => {
        setCode("");
        setAttempt((n) => n + 1);
        failure.set(problem);
        if (isApiError(problem) && problem.code === "mfa_no_pending_enrolment") {
          setPending(null);
          setStep("intro"); // the message says to start the setup again
        }
      },
    );
  };

  if (stopped === "mfa_enrolment_link_required" || stopped === "mfa_enrolment_link_invalid") {
    return (
      <LinkProblem
        problem={stopped === "mfa_enrolment_link_required" ? "required" : "invalid"}
        actionLabel={linkProblemLabel}
        onAction={onLinkProblem}
      />
    );
  }
  if (stopped !== null) {
    const timedOut = stopped === "mfa_no_pending_replacement";
    return (
      <>
        <h1>{t(timedOut ? "mfa.replace_title" : "state.session_expired_title")}</h1>
        <Banner kind="warning" role="alert" title={t(`err.${stopped}`)}>
          <ErrorCodeLine code={stopped} />
        </Banner>
        <div className="actions authcenter">
          <button
            type="button"
            className="btn btn-primary"
            autoFocus
            onClick={() => {
              if (timedOut) {
                setStopped(null);
                setStep("intro");
              } else {
                onSignInAgain();
              }
            }}
          >
            {t(timedOut ? "mfa.replace_restart" : "state.session_expired_cta")}
          </button>
          {timedOut ? (
            <button type="button" className="link-btn" onClick={onCancel}>
              {t("common.cancel")}
            </button>
          ) : null}
        </div>
      </>
    );
  }

  // Not while a request runs: a confirmed code cannot be called back, and its recovery codes would be lost.
  const cancel = (
    <button
      type="button"
      className="link-btn"
      aria-disabled={busy ? true : undefined}
      onClick={() => {
        if (!running.current) {
          onCancel();
        }
      }}
    >
      {cancelLabel}
    </button>
  );
  const off = busy || blocked ? true : undefined;
  const banner =
    error === null ? null : (
      <ErrorBanner ref={bannerRef} error={error} id="mfa-setup-error">
        {error.code === "invalid_mfa_code" ? <p>{t("mfa.clock_hint")}</p> : null}
        {error.code === "account_locked" ? <p>{t("mfa.lockout_note")}</p> : null}
      </ErrorBanner>
    );

  if (step === "codes") {
    return (
      <>
        <Stepper step={step} />
        <h1 ref={headingRef} tabIndex={-1}>
          {t("mfa.codes_title")}
        </h1>
        {replacing ? (
          <Banner kind="success">
            <p>{t("mfa.replace_done")}</p>
          </Banner>
        ) : null}
        <p>{t("mfa.codes_body")}</p>
        <RecoveryCodes codes={codes} />
        <form
          className="codesform"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            if (saved) {
              setCodes([]);
              onDone();
            } else {
              setSavedError(true);
              document.getElementById("mfa-saved")?.focus();
            }
          }}
        >
          <CheckboxField
            id="mfa-saved"
            label={t("mfa.codes_saved")}
            checked={saved}
            onChange={(checked) => {
              setSaved(checked);
              setSavedError(false);
            }}
            error={savedError ? t("mfa.codes_saved_required") : null}
          />
          <div className="actions authcenter">
            <button type="submit" className="btn btn-primary">
              {t("mfa.codes_continue")}
            </button>
          </div>
        </form>
      </>
    );
  }

  if (step === "confirm") {
    return (
      <>
        <Stepper step={step} />
        <h1 ref={headingRef} tabIndex={-1}>
          {t("mfa.confirm_title")}
        </h1>
        <p>{t(replacing ? "mfa.replace_confirm_body" : "mfa.confirm_body")}</p>
        {banner}
        <form
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            verify(code);
          }}
        >
          <DigitsInput
            key={attempt}
            onChange={setCode}
            onComplete={verify}
            invalid={error?.code === "invalid_mfa_code"}
            disabled={blocked}
            describedBy="mfa-code-hint"
            autoFocus={attempt === 0}
          />
          <p className="hint center" id="mfa-code-hint">
            {t("mfa.code_hint")}
          </p>
          <p className="center muted" role="status">
            {busy ? t("mfa.verifying") : ""}
          </p>
          <div className="actions authcenter">
            <button type="submit" className="btn btn-primary" aria-disabled={off ?? (code.length < CODE_LENGTH ? true : undefined)}>
              {t(replacing ? "mfa.replace_confirm_submit" : "mfa.confirm_submit")}
            </button>
            <button
              type="button"
              className="btn"
              aria-disabled={busy ? true : undefined}
              onClick={() => {
                if (running.current) {
                  return;
                }
                failure.clear();
                setCode("");
                setStep("scan");
              }}
            >
              <Icon name="arrow_back" />
              {t("common.back")}
            </button>
            {replacing ? cancel : null}
          </div>
        </form>
      </>
    );
  }

  if (step === "scan" && pending !== null) {
    return (
      <>
        <Stepper step={step} />
        <h1 ref={headingRef} tabIndex={-1}>
          {t("mfa.scan_title")}
        </h1>
        <p>{t(replacing ? "mfa.replace_scan_body" : "mfa.scan_body")}</p>
        {pending.expires_in === undefined ? null : (
          <Banner kind="info">
            <p>{t("mfa.replace_time_limit", { minutes: Math.max(1, Math.floor(pending.expires_in / 60)) })}</p>
          </Banner>
        )}
        <SetupKey pending={pending} />
        <div className="actions authcenter">
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => {
              setAttempt(0);
              setStep("confirm");
            }}
          >
            {t("common.next")}
          </button>
          {replacing ? cancel : null}
        </div>
      </>
    );
  }

  return (
    <>
      <Stepper step="intro" />
      <h1 ref={headingRef} tabIndex={-1}>
        {t(replacing ? "mfa.replace_title" : "mfa.enrol_title")}
      </h1>
      {replacing ? (
        <Banner kind="info" title={t("mfa.replace_intro_title")}>
          <p>{t("mfa.replace_intro_body")}</p>
        </Banner>
      ) : (
        <>
          {askPassword ? null : (
            <Banner kind="info">
              <p>{t("mfa.enrol_required_notice")}</p>
            </Banner>
          )}
          <h2>{t("mfa.enrol_intro_title")}</h2>
          <p>{t("mfa.enrol_intro_body")}</p>
          <p className="muted">{t("mfa.enrol_apps")}</p>
        </>
      )}
      {banner}
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void start();
        }}
      >
        {askPassword ? (
          <PasswordField
            ref={passwordRef}
            id="mfa-setup-password"
            label={t("auth.password")}
            value={password}
            onChange={setPassword}
            error={passwordError}
            hint={t("mfa.enrol_password_hint")}
            required
            autoComplete="current-password"
          />
        ) : null}
        <div className="actions authcenter">
          <button type="submit" className="btn btn-primary" aria-disabled={off}>
            {t("mfa.enrol_start")}
          </button>
          {cancel}
        </div>
      </form>
      {askStepUp ? (
        <StepUpDialog
          onVerified={() => {
            setAskStepUp(false);
            void start();
          }}
          onClose={() => {
            setAskStepUp(false);
            setPassword("");
          }}
        />
      ) : null}
    </>
  );
}
