import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "../auth/AuthContext";
import { isApiError } from "../api/errors";
import { ErrorBanner } from "./Banner";
import { TextField } from "./Field";
import { useFailure } from "./useFailure";

/**
 * MFA PLACEHOLDER step (docs/design/flows.md "MFA placeholder (S2-02, provisional)").
 * One code field: the backend takes a six-digit code or a recovery code in the same field and
 * never says which kind was wrong. Surrounding whitespace is trimmed (S2-02 review).
 * The challenge stays in component state; it is never stored.
 */
export function MfaCodeForm({
  challenge,
  titleId,
  onSignedIn,
  onBack,
}: {
  challenge: string;
  /** Set when shown inside a dialog: the title is an h2 with this id instead of the page h1. */
  titleId?: string;
  onSignedIn: () => void;
  onBack: () => void;
}): React.JSX.Element {
  const { t } = useTranslation();
  const { completeMfa } = useAuth();
  const [code, setCode] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const failure = useFailure();
  const { error, blocked } = failure;
  const [busy, setBusy] = useState(false);
  const bannerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const { version } = failure;
  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);

  const submit = async (event: React.SyntheticEvent): Promise<void> => {
    event.preventDefault();
    if (busy || blocked) {
      return;
    }
    if (code.trim() === "") {
      setFieldError(t("val.required"));
      inputRef.current?.focus();
      return;
    }
    setFieldError(null);
    failure.clear();
    setBusy(true);
    try {
      await completeMfa(challenge, code);
      onSignedIn();
    } catch (problem) {
      setCode("");
      if (isApiError(problem) && (problem.code === "invalid_mfa_code" || problem.code === "invalid_request")) {
        setFieldError(t("err.invalid_mfa_code"));
        inputRef.current?.focus();
      } else {
        failure.set(problem);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {titleId === undefined ? <h1>{t("mfa.title")}</h1> : <h2 id={titleId}>{t("mfa.title")}</h2>}
      <p>{t("mfa.body")}</p>
      {error === null ? null : (
        <ErrorBanner ref={bannerRef} error={error} id="mfa-error" />
      )}
      <form onSubmit={(event) => void submit(event)} noValidate>
        <TextField
          ref={inputRef}
          id="mfa-code"
          label={t("mfa.code")}
          value={code}
          onChange={setCode}
          error={fieldError}
          required
          autoComplete="one-time-code"
          maxLength={32}
          autoFocus
        />
        <div className="actions authcenter">
          <button type="submit" className="btn btn-primary" aria-disabled={busy || blocked ? true : undefined}>
            {t("mfa.verify")}
          </button>
          <button type="button" className="link-btn"
            aria-disabled={busy ? true : undefined}
            onClick={() => {
              if (!busy) {
                onBack(); // a correct code being checked signs the member in: going back cannot stop it
              }
            }}
          >
            {t("auth.back_to_login")}
          </button>
        </div>
      </form>
    </>
  );
}
