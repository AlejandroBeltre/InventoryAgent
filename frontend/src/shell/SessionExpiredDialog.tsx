import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "../auth/AuthContext";
import { ErrorCodeLine, ErrorBanner } from "../components/Banner";
import { Dialog } from "../components/Dialog";
import { PasswordField, TextField } from "../components/Field";
import { ApiError } from "../api/errors";
import { MfaCodeForm } from "../components/MfaCodeForm";
import { useFailure } from "../components/useFailure";

/**
 * Session expired (flows.md): a non-dismissible alertdialog over the page. The page underneath
 * stays mounted, so unsaved form data is kept. The email is prefilled and read-only; the dialog
 * is the re-login. Esc does nothing.
 */
export function SessionExpiredDialog(): React.JSX.Element | null {
  const { t } = useTranslation();
  const { state, login } = useAuth();
  const [password, setPassword] = useState("");
  const [challenge, setChallenge] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const bannerRef = useRef<HTMLDivElement>(null);
  const { version } = failure;
  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);

  if (!state.sessionExpired || state.user === null) {
    return null;
  }
  const email = state.user.email;
  const code = state.sessionCode ?? "token_expired";

  const submit = async (event: React.SyntheticEvent): Promise<void> => {
    event.preventDefault();
    if (busy || failure.blocked) {
      return;
    }
    failure.clear();
    setBusy(true);
    try {
      const outcome = await login(email, password);
      setPassword("");
      if (outcome.kind === "mfa_required") {
        setChallenge(outcome.challenge);
      } else if (outcome.kind === "mfa_enrollment_required") {
        failure.set(new ApiError({ status: 401, code: "mfa_enrollment_required", detail: outcome.detail }));
      }
    } catch (problem) {
      setPassword("");
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog titleId="session-title" initialFocusId={challenge === null ? "relogin-password" : "mfa-code"} sticky>
      {challenge !== null ? (
        <MfaCodeForm
          titleId="session-title"
          challenge={challenge}
          onSignedIn={() => undefined}
          onBack={() => {
            setChallenge(null);
          }}
        />
      ) : (
        <>
          <h2 id="session-title">{t("state.session_expired_title")}</h2>
          <p>{t("state.session_expired_body")}</p>
          <ErrorCodeLine code={code} />
          {failure.error === null ? null : <ErrorBanner ref={bannerRef} error={failure.error} id="relogin-error" />}
          <form onSubmit={(event) => void submit(event)} noValidate>
            <TextField id="relogin-email" label={t("auth.email")} value={email} onChange={() => undefined} readOnly />
            <PasswordField
              id="relogin-password"
              label={t("auth.password")}
              value={password}
              onChange={setPassword}
              autoComplete="current-password"
            />
            <div className="actions">
              <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked ? true : undefined}>
                {busy ? t("auth.signing_in") : t("state.session_expired_cta")}
              </button>
            </div>
          </form>
        </>
      )}
    </Dialog>
  );
}
