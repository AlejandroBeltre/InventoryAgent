import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { requestPasswordReset } from "../api/auth";
import { Banner, ErrorBanner } from "../components/Banner";
import { TextField } from "../components/Field";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { isEmailShaped } from "./validation";

/** Mirrors the backend PASSWORD_RESET_TIMEOUT (3600 s) for the copy "expires in # hour". */
export const RESET_LINK_HOURS = 1;

export function ForgotPasswordPage(): React.JSX.Element {
  const { t } = useTranslation();
  usePageTitle("auth.reset_title");
  const [email, setEmail] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const bannerRef = useRef<HTMLDivElement>(null);
  const { version } = failure;
  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);

  const submit = async (event: React.SyntheticEvent): Promise<void> => {
    event.preventDefault();
    if (busy || failure.blocked) {
      return;
    }
    failure.clear();
    if (!isEmailShaped(email)) {
      setFieldError(t("val.email_invalid"));
      return;
    }
    setFieldError(null);
    setBusy(true);
    try {
      await requestPasswordReset(email.trim());
      setSent(true); // the same answer for every well-formed email: existence is never revealed
    } catch (problem) {
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };

  if (sent) {
    return (
      <>
        <h1>{t("auth.reset_sent_title")}</h1>
        <Banner kind="success" role="status">
          <p>{t("auth.reset_sent_body", { hours: RESET_LINK_HOURS })}</p>
        </Banner>
        <div className="actions">
          <Link to="/login">{t("auth.back_to_login")}</Link>
        </div>
      </>
    );
  }

  return (
    <>
      <h1>{t("auth.reset_title")}</h1>
      <p>{t("auth.reset_intro")}</p>
      {failure.error === null ? null : <ErrorBanner ref={bannerRef} error={failure.error} id="reset-error" />}
      <form onSubmit={(event) => void submit(event)} noValidate>
        <TextField
          id="reset-email"
          label={t("auth.email")}
          value={email}
          onChange={setEmail}
          error={fieldError}
          required
          autoComplete="username"
          inputMode="email"
          autoFocus
        />
        <div className="actions authcenter">
          <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked ? true : undefined}>
            {t("auth.reset_send")}
          </button>
          <Link to="/login">{t("auth.back_to_login")}</Link>
        </div>
      </form>
    </>
  );
}
