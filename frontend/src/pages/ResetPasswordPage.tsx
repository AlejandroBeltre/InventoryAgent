import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate } from "react-router";

import { confirmPasswordReset } from "../api/auth";
import { ApiError } from "../api/errors";
import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import { FormSummary, PasswordField, type SummaryItem } from "../components/Field";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { PASSWORD_MIN_LENGTH } from "../i18n/errorText";
import { newPasswordMessages } from "./passwordForm";

interface ResetLink {
  uid: string;
  token: string;
}

/** The emailed link is /reset-password#uid=...&token=... (a fragment is never sent to a server). */
function readLink(hash: string): ResetLink | null {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const uid = params.get("uid");
  const token = params.get("token");
  return uid !== null && uid !== "" && token !== null && token !== "" ? { uid, token } : null;
}

export function ResetPasswordPage(): React.JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const { announcePasswordReset } = useAuth();
  usePageTitle("auth.reset_confirm_title");

  // Read once, then take the token out of the address bar and the history entry.
  const [link] = useState<ResetLink | null>(() => readLink(location.hash));
  useEffect(() => {
    if (location.hash !== "") {
      void navigate({ pathname: location.pathname, search: location.search }, { replace: true });
    }
  }, [location.hash, location.pathname, location.search, navigate]);

  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<{ password?: string[]; confirm?: string }>({});
  const [tokenInvalid, setTokenInvalid] = useState(link === null);
  const [busy, setBusy] = useState(false);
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

  const submit = async (event: React.SyntheticEvent): Promise<void> => {
    event.preventDefault();
    if (busy || failure.blocked || link === null || tokenInvalid) {
      return;
    }
    failure.clear();
    const next: { password?: string[]; confirm?: string } = {};
    if (password === "") {
      next.password = [t("val.required")];
    }
    if (confirm === "") {
      next.confirm = t("val.required");
    } else if (confirm !== password) {
      next.confirm = t("val.password_mismatch");
    }
    setErrors(next);
    if (next.password !== undefined || next.confirm !== undefined) {
      setSummaryVersion((v) => v + 1);
      return;
    }
    setBusy(true);
    try {
      await confirmPasswordReset({ uid: link.uid, token: link.token, new_password: password });
      announcePasswordReset();
      void navigate("/login", { replace: true });
    } catch (problem) {
      setPassword("");
      setConfirm("");
      const messages = newPasswordMessages(t, problem);
      if (messages !== null) {
        setErrors({ password: messages });
        setSummaryVersion((v) => v + 1);
      } else if (problem instanceof ApiError && problem.code === "invalid_reset_token") {
        setTokenInvalid(true);
      } else {
        failure.set(problem);
      }
    } finally {
      setBusy(false);
    }
  };

  const summary: SummaryItem[] = [
    ...(errors.password === undefined ? [] : [{ fieldId: "reset-password", label: t("auth.new_password"), message: errors.password.join(" ") }]),
    ...(errors.confirm === undefined ? [] : [{ fieldId: "reset-confirm", label: t("auth.confirm_password"), message: errors.confirm }]),
  ];

  return (
    <>
      <h1>{t("auth.reset_confirm_title")}</h1>
      {tokenInvalid ? (
        <Banner kind="danger" title={t("err.reset_token_invalid")}>
          <ErrorCodeLine code="invalid_reset_token" />
          <p>
            <Link to="/forgot-password">{t("auth.reset_send")}</Link>
          </p>
        </Banner>
      ) : null}
      {failure.error === null ? null : <ErrorBanner ref={bannerRef} error={failure.error} id="reset-confirm-error" />}
      <form onSubmit={(event) => void submit(event)} noValidate>
        <FormSummary ref={summaryRef} items={summary} />
        <PasswordField
          id="reset-password"
          label={t("auth.new_password")}
          value={password}
          onChange={setPassword}
          error={errors.password}
          hint={t("auth.password_hint", { min: PASSWORD_MIN_LENGTH })}
          required
          autoComplete="new-password"
          autoFocus
        />
        <PasswordField
          id="reset-confirm"
          label={t("auth.confirm_password")}
          value={confirm}
          onChange={setConfirm}
          error={errors.confirm}
          required
          autoComplete="new-password"
        />
        <div className="actions">
          <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked || tokenInvalid ? true : undefined}>
            {t("auth.reset_confirm_submit")}
          </button>
        </div>
      </form>
    </>
  );
}
