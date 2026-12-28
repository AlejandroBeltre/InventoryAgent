import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { isApiError } from "../api/errors";
import { fetchMfaStatus, stepUp } from "../api/mfa";
import { useLoad } from "../data/useLoad";
import { ErrorBanner } from "./Banner";
import { Dialog } from "./Dialog";
import { TextField } from "./Field";
import { useFailure } from "./useFailure";

interface StepUpDialogProps {
  onVerified: () => void;
  onClose: () => void;
  /** Instead of "Cancel", for an action that is a cancellation itself. */
  closeLabel?: string;
}

/**
 * "Confirm it is you" (flows.md "Step-up dialog"), before a sensitive action or when the API
 * answers `step_up_required`. One field takes an app code or a recovery code. The server decides
 * whether the proof counts; `onVerified` only continues what the member asked for.
 */
export function StepUpDialog({ onVerified, onClose, closeLabel }: StepUpDialogProps): React.JSX.Element {
  const { t } = useTranslation();
  const [code, setCode] = useState("");
  const [fieldError, setFieldError] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const { error, blocked, version } = failure;
  /** False once the dialog is gone: a late answer must not run an action the member cancelled. */
  const open = useRef(true);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);
  const inputRef = useRef<HTMLInputElement>(null);
  const bannerRef = useRef<HTMLDivElement>(null);
  // The validity window comes from the API and is never assumed.
  const status = useLoad(useCallback((signal: AbortSignal) => fetchMfaStatus(signal), []));

  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);

  const submit = async (): Promise<void> => {
    if (busy || blocked) {
      return;
    }
    if (code.trim() === "") {
      setFieldError([t("val.required")]);
      inputRef.current?.focus();
      return;
    }
    setFieldError([]);
    failure.clear();
    setBusy(true);
    try {
      await stepUp(code);
      if (open.current) {
        onVerified();
      }
    } catch (problem) {
      if (!open.current) {
        return;
      }
      setCode("");
      if (isApiError(problem) && (problem.code === "invalid_mfa_code" || problem.code === "invalid_request")) {
        setFieldError([t("err.invalid_mfa_code"), t("mfa.clock_hint")]);
        inputRef.current?.focus();
      } else {
        failure.set(problem);
      }
    } finally {
      if (open.current) {
        setBusy(false);
      }
    }
  };

  const close = (): void => {
    open.current = false;
    onClose();
  };

  return (
    <Dialog titleId="stepup-title" initialFocusId="stepup-code" alert onClose={close}>
      <h2 id="stepup-title">{t("stepup.title")}</h2>
      {status.data === null ? null : <p>{t("stepup.body", { minutes: status.data.step_up.max_age_minutes })}</p>}
      {error === null ? null : (
        <ErrorBanner ref={bannerRef} error={error} id="stepup-error">
          {error.code === "account_locked" ? <p>{t("mfa.lockout_note")}</p> : null}
          {error.code === "mfa_not_enabled" ? <p>{t("stepup.not_enabled")}</p> : null}
        </ErrorBanner>
      )}
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <TextField
          ref={inputRef}
          id="stepup-code"
          label={t("mfa.code")}
          value={code}
          onChange={setCode}
          error={fieldError}
          required
          autoComplete="one-time-code"
          hint={t("mfa.code_hint")}
          maxLength={32}
          disabled={blocked}
        />
        <div className="actions">
          <button type="submit" className="btn btn-primary" aria-disabled={busy || blocked ? true : undefined}>
            {t("stepup.submit")}
          </button>
          <button type="button" className="btn" onClick={close}>
            {closeLabel ?? t("common.cancel")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
