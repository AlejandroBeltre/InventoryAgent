import type React from "react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useLocation, useNavigate } from "react-router";

import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import { MfaCodeForm } from "../components/MfaCodeForm";
import { SignInForm } from "../components/SignInForm";
import { usePageTitle } from "../components/usePageTitle";
import { describeError } from "../i18n/errorText";
import { LinkProblem } from "../mfa/LinkProblem";
import { safeInternalPath } from "./validation";

interface FromState {
  from?: { pathname?: string; search?: string };
}

export function LoginPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { state, login, clearNotice } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  usePageTitle("auth.login_title");

  const [challenge, setChallenge] = useState<string | null>(null);
  const [needsLink, setNeedsLink] = useState(false);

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

  const signIn = async (email: string, password: string): Promise<void> => {
    const outcome = await login(email, password);
    if (outcome.kind === "mfa_required") {
      setChallenge(outcome.challenge);
    } else if (outcome.kind === "mfa_enrollment_required") {
      setNeedsLink(true); // a required first setup starts only from an administrator's link
    } else {
      finishSignIn();
    }
  };

  if (needsLink) {
    return (
      <LinkProblem
        problem="required"
        actionLabel={t("mfa.back_to_signin")}
        onAction={() => {
          setNeedsLink(false);
        }}
      />
    );
  }
  if (challenge !== null) {
    return (
      <MfaCodeForm
        challenge={challenge}
        onSignedIn={finishSignIn}
        onBack={() => {
          setChallenge(null);
        }}
      />
    );
  }

  const notice = state.notice;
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
      <SignInForm idPrefix="login" onSubmit={signIn}>
        <Link to="/forgot-password">{t("auth.forgot")}</Link>
      </SignInForm>
    </>
  );
}
