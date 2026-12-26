import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import { isApiError } from "../api/errors";
import { issueEnrolmentLink, resetMemberMfa } from "../api/members";
import type { IssuedLink, Member } from "../api/types";
import { Banner, ErrorBanner } from "../components/Banner";
import { Dialog } from "../components/Dialog";
import { PasswordField } from "../components/Field";
import { Icon } from "../components/Icon";
import { useFailure } from "../components/useFailure";
import { formatDateTime } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { copyText } from "../mfa/copyText";

export type MemberAction = "link" | "reset";

/** Answers that mean the row on the page is out of date. */
const STALE_CODES: readonly string[] = ["member_not_found", "member_inactive", "mfa_already_enabled", "mfa_not_enabled", "conflict"];

/** No answer, or none that says what happened: the server may have done it. */
function outcomeUnknown(problem: unknown): boolean {
  return !isApiError(problem) || problem.status >= 500 || problem.code === "unexpected_response";
}

interface MemberActionDialogProps {
  action: MemberAction;
  member: Member;
  onIssued: (link: IssuedLink) => void;
  /** The server wants a fresh proof before it does this. */
  onStepUp: () => void;
  /** The member changed, or may have changed, since the list was loaded. */
  onStale: () => void;
  onClose: () => void;
}

/** The administrator's password, for a new one-time link or a reset. A reset first says what it does. */
export function MemberActionDialog({ action, member, onIssued, onStepUp, onStale, onClose }: MemberActionDialogProps): React.JSX.Element {
  const { t } = useTranslation();
  const online = useOnline();
  const [password, setPassword] = useState("");
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const failure = useFailure();
  const { error, blocked, version } = failure;
  const bannerRef = useRef<HTMLDivElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const reset = action === "reset";
  const off = busy || blocked || !online;

  useEffect(() => {
    if (version > 0) {
      bannerRef.current?.focus();
    }
  }, [version]);

  // What was sent cannot be taken back, and its answer may be a link: stay until it arrives.
  const close = (): void => {
    if (!busy) {
      onClose();
    }
  };

  const submit = async (): Promise<void> => {
    if (off) {
      return;
    }
    if (password === "") {
      setMissing(true);
      passwordRef.current?.focus();
      return;
    }
    failure.clear();
    setBusy(true);
    try {
      onIssued(await (reset ? resetMemberMfa : issueEnrolmentLink)(member.id, password));
    } catch (problem) {
      setPassword("");
      if (isApiError(problem) && problem.code === "step_up_required") {
        onStepUp();
        return;
      }
      const unclear = outcomeUnknown(problem);
      setUnknown(unclear);
      failure.set(problem);
      if (unclear || (isApiError(problem) && STALE_CODES.includes(problem.code))) {
        onStale();
      }
    } finally {
      setBusy(false);
    }
  };

  const cancel = (
    <button type="button" className="btn" id="member-cancel" aria-disabled={busy ? true : undefined} onClick={close}>
      {t("common.cancel")}
    </button>
  );
  return (
    <Dialog titleId="member-title" initialFocusId={reset ? "member-cancel" : "member-password"} alert={reset} onClose={close}>
      <h2 id="member-title">{t(reset ? "team.reset_title" : "team.link_title")}</h2>
      {error === null ? null : <ErrorBanner ref={bannerRef} error={unknown ? { ...error, text: t("team.outcome_unknown") } : error} id="member-error" />}
      {reset ? (
        <>
          <p>
            <strong>{member.email}</strong>
          </p>
          <Banner kind="warning">
            <p>{t("team.reset_check", { email: member.email })}</p>
          </Banner>
          <ul className="effects">
            <li>{t("team.reset_effect_sessions")}</li>
            <li>{t("team.reset_effect_app")}</li>
            <li>{t("team.reset_effect_link")}</li>
          </ul>
          <p className="muted">{t("team.reset_audit")}</p>
        </>
      ) : (
        <p>{t("team.link_body", { email: member.email })}</p>
      )}
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <PasswordField
          ref={passwordRef}
          id="member-password"
          label={t("team.your_password")}
          hint={t("team.your_password_hint")}
          value={password}
          onChange={(next) => {
            setPassword(next);
            setMissing(false);
          }}
          error={missing ? [t("val.required")] : []}
          required
          autoComplete="current-password"
        />
        <div className="actions">
          <button type="submit" className={`btn ${reset ? "btn-danger" : "btn-primary"}`} aria-disabled={off ? true : undefined}>
            {t(reset ? "team.reset_submit" : "team.link_submit")}
          </button>
          {cancel}
        </div>
      </form>
    </Dialog>
  );
}

interface IssuedLinkDialogProps {
  action: MemberAction;
  member: Member;
  link: IssuedLink;
  onClose: () => void;
}

/** The new link, shown once. It lives only in the page's state and is gone when this closes. */
export function IssuedLinkDialog({ action, member, link, onClose }: IssuedLinkDialogProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [copied, setCopied] = useState<boolean | null>(null);
  const linkRef = useRef<HTMLInputElement>(null);
  return (
    <Dialog titleId="issued-title" initialFocusId="issued-copy" onClose={onClose}>
      <h2 id="issued-title">{t("team.issued_title")}</h2>
      {action === "reset" ? (
        <Banner kind="success">
          <p>{t("team.reset_done")}</p>
        </Banner>
      ) : null}
      <p>{t("team.issued_for", { email: member.email, date: formatDateTime(link.expires_at, language) })}</p>
      <div className="field">
        <label htmlFor="issued-link">{t("team.issued_label")}</label>
        <div className="linkrow">
          <input ref={linkRef} className="input mono" id="issued-link" readOnly value={link.enrolment_url} aria-describedby="issued-notes" />
          <button
            type="button"
            className="btn btn-primary"
            id="issued-copy"
            onClick={() => {
              setCopied(null);
              void copyText(link.enrolment_url, null).then((done) => {
                setCopied(done);
                if (!done) {
                  linkRef.current?.focus();
                  linkRef.current?.select(); // the browser refused: ready for a manual copy
                }
              });
            }}
          >
            <Icon name="content_copy" />
            {t("team.issued_copy")}
          </button>
        </div>
        {/* In the dialog: a toast would be hidden behind it. */}
        <p role="status" className="hint">
          {copied === null ? "" : t(copied ? "mfa.copied" : "team.issued_copy_failed")}
        </p>
      </div>
      <div id="issued-notes">
        <Banner kind="warning">
          <p>{t("team.issued_once")}</p>
        </Banner>
        <p>{t("team.issued_deliver")}</p>
      </div>
      <div className="actions">
        <button type="button" className="btn" onClick={onClose}>
          {t("team.issued_done")}
        </button>
      </div>
    </Dialog>
  );
}
