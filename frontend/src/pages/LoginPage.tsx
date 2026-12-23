import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useLocation, useNavigate } from "react-router";

import { ApiError } from "../api/errors";
import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import { FormSummary, PasswordField, TextField, type SummaryItem } from "../components/Field";
import { MfaCodeForm } from "../components/MfaCodeForm";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { describeError } from "../i18n/errorText";
import { isEmailShaped, safeInternalPath } from "./validation";

interface FromState {
  from?: { pathname?: string; search?: string };
}

export function LoginPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { state, login, clearNotice } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  usePageTitle("auth.login_title");

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<{ email?: string; password?: string }>({});
  const [challenge, setChallenge] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const emailRef = useRef<HTMLInputElement>(null);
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
  useEffect(() => {
    emailRef.current?.focus();
  }, [challenge]);

  const from = safeInternalPath((location.state as FromState | null)?.from?.pathname);
  const destination = (): string => {
    return state.user?.state === "no_active_tenant" ? "/no-organisation" : (from ?? "/");
  };

  if ((state.status === "active" || state.status === "no_tenant") && !state.sessionExpired) {
    return <Navigate to={destination()} replace />;
  }

  const finishSignIn = (): void => {
    clearNotice();
    void navigate(from ?? "/", { replace: true });
  };

  const submit = async (event: React.SyntheticEvent): Promise<void> => {
    event.preventDefault();
    if (busy || failure.blocked) {
      return;
    }
    const next: { email?: string; password?: string } = {};
    if (email.trim() === "") {
      next.email = t("val.required");
    } else if (!isEmailShaped(email)) {
      next.email = t("val.email_invalid");
    }
    if (password === "") {
      next.password = t("val.required");
    }
    setErrors(next);
    failure.clear();
    if (next.email !== undefined || next.password !== undefined) {
      setSummaryVersion((v) => v + 1);
      return;
    }
    setBusy(true);
    try {
      const outcome = await login(email.trim(), password);
      if (outcome.kind === "mfa_required") {
        setChallenge(outcome.challenge);
      } else if (outcome.kind === "mfa_enrollment_required") {
        // No enrolment screen is designed yet (S2-02 design need): show the server message and code.
        failure.set(new ApiError({ status: 401, code: "mfa_enrollment_required", detail: outcome.detail }));
      } else {
        finishSignIn();
      }
    } catch (problem) {
      setPassword("");
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };

  if (challenge !== null) {
    return (
      <MfaCodeForm
        challenge={challenge}
        onSignedIn={finishSignIn}
        onBack={() => {
          setChallenge(null);
          setPassword("");
        }}
      />
    );
  }

  const summary: SummaryItem[] = [
    ...(errors.email === undefined ? [] : [{ fieldId: "login-email", label: t("auth.email"), message: errors.email }]),
    ...(errors.password === undefined ? [] : [{ fieldId: "login-password", label: t("auth.password"), message: errors.password }]),
  ];
  const notice = state.notice;
  const failureBanner =
    failure.error === null ? null : failure.error.code === "rate_limited" ? (
      <Banner ref={bannerRef} kind="warning" role="alert" id="login-error" liveOff title={failure.error.text}>
        <ErrorCodeLine code={failure.error.code} />
      </Banner>
    ) : (
      <ErrorBanner ref={bannerRef} error={failure.error} id="login-error" />
    );

  return (
    <>
      <h1>{t("auth.login_title")}</h1>
      {notice?.kind === "session_expired" ? (
        <Banner kind="info" title={t("auth.session_expired_notice")}>
          <ErrorCodeLine code="token_expired" />
        </Banner>
      ) : null}
      {notice?.kind === "logged_out" ? <Banner kind="success" title={t("auth.logged_out_notice")} /> : null}
      {notice?.kind === "password_reset_done" ? <Banner kind="success" title={t("auth.reset_done")} /> : null}
      {notice?.kind === "logout_failed" ? (
        <ErrorBanner error={describeError(t, notice.error)}>
          <p>{t("auth.logged_out_notice")}</p>
        </ErrorBanner>
      ) : null}
      {failureBanner}
      <form onSubmit={(event) => void submit(event)} noValidate>
        <FormSummary ref={summaryRef} items={summary} />
        <TextField
          ref={emailRef}
          id="login-email"
          label={t("auth.email")}
          value={email}
          onChange={setEmail}
          error={errors.email}
          required
          autoComplete="username"
          inputMode="email"
          autoFocus
        />
        <PasswordField
          id="login-password"
          label={t("auth.password")}
          value={password}
          onChange={setPassword}
          error={errors.password}
          required
          autoComplete="current-password"
        />
        <div className="actions authcenter">
          <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked ? true : undefined}>
            {busy ? t("auth.signing_in") : t("auth.submit")}
          </button>
          <Link to="/forgot-password">{t("auth.forgot")}</Link>
        </div>
      </form>
    </>
  );
}
