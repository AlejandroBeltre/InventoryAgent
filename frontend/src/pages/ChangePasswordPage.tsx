import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { isApiError } from "../api/errors";
import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorBanner } from "../components/Banner";
import { FormSummary, PasswordField, type SummaryItem } from "../components/Field";
import { StepUpDialog } from "../components/StepUpDialog";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { PASSWORD_MIN_LENGTH } from "../i18n/errorText";
import { isCurrentPasswordError, newPasswordMessages } from "./passwordForm";

type Errors = { current?: string; password?: string[]; confirm?: string };

export function ChangePasswordPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { state, changePassword } = useAuth();
  usePageTitle("pw.title");
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<Errors>({});
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [askStepUp, setAskStepUp] = useState(false);
  const failure = useFailure();
  const summaryRef = useRef<HTMLDivElement>(null);
  const bannerRef = useRef<HTMLDivElement>(null);
  const [summaryVersion, setSummaryVersion] = useState(0);
  const { version } = failure;
  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);
  useEffect(() => {
    if (summaryVersion > 0) {
      summaryRef.current?.focus();
    }
  }, [summaryVersion]);

  const home = state.status === "no_tenant" ? "/no-organisation" : "/";

  const submit = async (): Promise<void> => {
    if (busy || failure.blocked) {
      return;
    }
    failure.clear();
    setDone(false);
    const next: Errors = {};
    if (current === "") {
      next.current = t("val.required");
    }
    if (password === "") {
      next.password = [t("val.required")];
    }
    if (confirm === "") {
      next.confirm = t("val.required");
    } else if (confirm !== password) {
      next.confirm = t("val.password_mismatch");
    }
    setErrors(next);
    if (next.current !== undefined || next.password !== undefined || next.confirm !== undefined) {
      setSummaryVersion((v) => v + 1);
      return;
    }
    setBusy(true);
    try {
      await changePassword({ current_password: current, new_password: password });
      setCurrent("");
      setPassword("");
      setConfirm("");
      setDone(true);
    } catch (problem) {
      if (isApiError(problem) && problem.code === "step_up_required") {
        setAskStepUp(true); // the form is kept and sent again after the verification
        return;
      }
      setCurrent("");
      const messages = newPasswordMessages(t, problem);
      if (isCurrentPasswordError(problem)) {
        setErrors({ current: t("err.password_incorrect") });
        setSummaryVersion((v) => v + 1);
      } else if (messages !== null) {
        setErrors({ password: messages });
        setSummaryVersion((v) => v + 1);
      } else {
        // includes password_unchanged and 429s
        failure.set(problem);
      }
    } finally {
      setBusy(false);
    }
  };

  const summary: SummaryItem[] = [
    ...(errors.current === undefined ? [] : [{ fieldId: "pw-current", label: t("pw.current"), message: errors.current }]),
    ...(errors.password === undefined ? [] : [{ fieldId: "pw-new", label: t("auth.new_password"), message: errors.password.join(" ") }]),
    ...(errors.confirm === undefined ? [] : [{ fieldId: "pw-confirm", label: t("auth.confirm_password"), message: errors.confirm }]),
  ];

  return (
    <>
      <h1>{t("pw.title")}</h1>
      {done ? <Banner kind="success" title={t("pw.done")} /> : null}
      {failure.error === null ? null : <ErrorBanner ref={bannerRef} error={failure.error} id="pw-error" />}
      <form onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }} noValidate>
        <FormSummary ref={summaryRef} items={summary} />
        <PasswordField
          id="pw-current"
          label={t("pw.current")}
          value={current}
          onChange={setCurrent}
          error={errors.current}
          required
          autoComplete="current-password"
          autoFocus
        />
        <PasswordField
          id="pw-new"
          label={t("auth.new_password")}
          value={password}
          onChange={setPassword}
          error={errors.password}
          hint={t("auth.password_hint", { min: PASSWORD_MIN_LENGTH })}
          required
          autoComplete="new-password"
        />
        <PasswordField
          id="pw-confirm"
          label={t("auth.confirm_password")}
          value={confirm}
          onChange={setConfirm}
          error={errors.confirm}
          required
          autoComplete="new-password"
        />
        <div className="actions">
          <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked ? true : undefined}>
            {t("pw.submit")}
          </button>
          <Link to={home}>{t("common.cancel")}</Link>
        </div>
      </form>
      {askStepUp ? (
        <StepUpDialog
          onVerified={() => {
            setAskStepUp(false);
            void submit();
          }}
          onClose={() => {
            setAskStepUp(false);
          }}
        />
      ) : null}
    </>
  );
}
