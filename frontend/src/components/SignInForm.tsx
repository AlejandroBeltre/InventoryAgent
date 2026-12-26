import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { isEmailShaped } from "../pages/validation";
import { Banner, ErrorBanner, ErrorCodeLine } from "./Banner";
import { FormSummary, PasswordField, TextField, type SummaryItem } from "./Field";
import { useFailure } from "./useFailure";

interface SignInFormProps {
  idPrefix: string;
  /** Rejects with the error to show. */
  onSubmit: (email: string, password: string) => Promise<void>;
  /** The app is still checking for a session: signing in now could race with that answer. */
  waiting?: boolean;
  /** More actions under the button. */
  children?: React.ReactNode;
}

/** Email and password with the login rules: generic failure, lockout and rate-limit waits. */
export function SignInForm({ idPrefix, onSubmit, waiting, children }: SignInFormProps): React.JSX.Element {
  const { t } = useTranslation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<{ email?: string; password?: string }>({});
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const { version, error, blocked } = failure;
  const emailRef = useRef<HTMLInputElement>(null);
  const summaryRef = useRef<HTMLDivElement>(null);
  const bannerRef = useRef<HTMLDivElement>(null);
  const [summaryVersion, setSummaryVersion] = useState(0);
  const off = busy || blocked || waiting === true;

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
  }, []);

  const submit = async (event: React.SyntheticEvent): Promise<void> => {
    event.preventDefault();
    if (off) {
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
      await onSubmit(email.trim(), password);
    } catch (problem) {
      setPassword("");
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };

  const emailId = `${idPrefix}-email`;
  const passwordId = `${idPrefix}-password`;
  const summary: SummaryItem[] = [
    ...(errors.email === undefined ? [] : [{ fieldId: emailId, label: t("auth.email"), message: errors.email }]),
    ...(errors.password === undefined ? [] : [{ fieldId: passwordId, label: t("auth.password"), message: errors.password }]),
  ];
  return (
    <>
      {error === null ? null : error.code === "rate_limited" ? (
        <Banner ref={bannerRef} kind="warning" role="alert" id={`${idPrefix}-error`} liveOff title={error.text}>
          <ErrorCodeLine code={error.code} />
        </Banner>
      ) : (
        <ErrorBanner ref={bannerRef} error={error} id={`${idPrefix}-error`} />
      )}
      <form onSubmit={(event) => void submit(event)} noValidate>
        <FormSummary ref={summaryRef} items={summary} />
        <TextField
          ref={emailRef}
          id={emailId}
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
          id={passwordId}
          label={t("auth.password")}
          value={password}
          onChange={setPassword}
          error={errors.password}
          required
          autoComplete="current-password"
        />
        <div className="actions authcenter">
          <button type="submit" className="btn btn-primary" aria-disabled={off ? true : undefined}>
            {busy ? t("auth.signing_in") : t("auth.submit")}
          </button>
          {children}
        </div>
      </form>
    </>
  );
}
