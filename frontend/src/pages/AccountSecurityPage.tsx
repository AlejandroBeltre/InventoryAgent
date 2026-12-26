import type React from "react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";

import { isApiError } from "../api/errors";
import { beginEnrolment, beginReplacement, confirmReplacement, disableMfa, fetchMfaStatus, regenerateRecoveryCodes } from "../api/mfa";
import type { MfaStatus } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { Icon } from "../components/Icon";
import { StepUpDialog } from "../components/StepUpDialog";
import { useToast } from "../components/toastContext";
import { useFailure } from "../components/useFailure";
import { usePageTitle } from "../components/usePageTitle";
import { useLoad } from "../data/useLoad";
import { RecoveryCodes } from "../mfa/RecoveryCodes";
import { SetupFlow } from "../mfa/SetupFlow";
import { LoadFailedBanner, LoadingState } from "../shell/States";

export const SECURITY_PATH = "/account/security";
const LOW_CODES = 3;

type Action = "regenerate" | "disable" | "replace";

/** Account security (security.html): two-step status, recovery codes, turn off, replace. */
export function AccountSecurityPage(): React.JSX.Element {
  const { t } = useTranslation();
  usePageTitle("security.title");
  const status = useLoad(useCallback((signal: AbortSignal) => fetchMfaStatus(signal), []));
  return (
    <>
      <h1>{t("security.title")}</h1>
      {/* A failed reload never takes the card away: it may be showing new recovery codes (S2-33 review F2). */}
      {status.error === null ? null : <LoadFailedBanner error={status.error} onRetry={status.reload} />}
      {status.data !== null ? (
        <SecurityCard status={status.data} reload={status.reload} />
      ) : status.error === null ? (
        <LoadingState />
      ) : null}
    </>
  );
}

function SecurityCard({ status, reload }: { status: MfaStatus; reload: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const toast = useToast();
  /** Waiting for the step-up. Every action asks for one first. */
  const [asking, setAsking] = useState<Action | null>(null);
  const [confirmOff, setConfirmOff] = useState(false);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const failure = useFailure();
  const { enabled, enrolment_pending: started, recovery_codes_remaining: left, required, required_reason: reason } = status;

  const run = async (action: Action, work: () => Promise<void>): Promise<void> => {
    failure.clear();
    setBusy(true);
    try {
      await work();
      reload();
    } catch (problem) {
      if (isApiError(problem) && problem.code === "step_up_required") {
        setConfirmOff(false);
        setAsking(action); // the proof went stale meanwhile
        return;
      }
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };
  const verified = (action: Action): void => {
    setAsking(null);
    if (action === "replace") {
      void navigate(`${SECURITY_PATH}/replace`);
    } else if (action === "disable") {
      setConfirmOff(true);
    } else {
      setCodes(null); // never leave the old set on screen: it stops working now
      void run("regenerate", async () => {
        setCodes(await regenerateRecoveryCodes());
      });
    }
  };
  const ask = (action: Action) => (): void => {
    if (!busy && !failure.blocked) {
      failure.clear();
      setAsking(action);
    }
  };

  return (
    <section className="card" aria-labelledby="security-mfa">
      <h2 id="security-mfa">
        {t("security.mfa_title")}{" "}
        <span className={`badge badge-${enabled ? "success" : started ? "warning" : "neutral"}`}>{t(enabled ? "security.status_on" : started ? "security.status_pending" : "security.status_off")}</span>
      </h2>
      {required ? (
        <Banner kind="info" title={t("security.required")}>
          {reason === null ? null : <p>{t(`security.required_reason.${reason}`)}</p>}
        </Banner>
      ) : null}
      {failure.error === null || confirmOff ? null : <ErrorBanner error={failure.error} />}
      {enabled ? (
        <>
          <p>{t("mfa.remaining_recovery", { count: left })}</p>
          {left <= LOW_CODES ? (
            <Banner kind="warning">
              <p>{t("security.recovery_low", { count: left })}</p>
            </Banner>
          ) : null}
          <h3>{t("security.regenerate")}</h3>
          <p className="muted">{t("security.regenerate_body")}</p>
          <p>
            <button type="button" className="btn" aria-disabled={busy ? true : undefined} onClick={ask("regenerate")}>
              <Icon name="autorenew" />
              {t("security.regenerate")}
            </button>
          </p>
          {codes === null ? null : <RecoveryCodes codes={codes} />}
          <h3>{t("security.disable")}</h3>
          {required ? (
            <Banner kind="info">
              <p>{t("security.disable_blocked")}</p>
              <ErrorCodeLine code="mfa_required_by_policy" />
            </Banner>
          ) : (
            <>
              <p className="muted">{t("security.disable_body")}</p>
              <p>
                <button type="button" className="btn btn-danger" aria-disabled={busy ? true : undefined} onClick={ask("disable")}>
                  <Icon name="block" />
                  {t("security.disable")}
                </button>
              </p>
            </>
          )}
          <h3>{t("security.replace")}</h3>
          <p className="muted">{t("security.replace_body")}</p>
          <p>
            <button type="button" className="btn" aria-disabled={busy ? true : undefined} onClick={ask("replace")}>
              <Icon name="phonelink_setup" />
              {t("security.replace")}
            </button>
          </p>
          <p className="hint">{t("security.replace_lost")}</p>
        </>
      ) : (
        <>
          <p>{t("mfa.enrol_intro_body")}</p>
          <p>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                void navigate(`${SECURITY_PATH}/setup`);
              }}
            >
              <Icon name="shield_lock" />
              {t(started ? "mfa.enrol_start" : "security.enrol")}
            </button>
          </p>
        </>
      )}
      {asking === null ? null : (
        <StepUpDialog
          onVerified={() => {
            verified(asking);
          }}
          onClose={() => {
            setAsking(null);
          }}
        />
      )}
      {confirmOff ? (
        <ConfirmDialog
          title={t("security.disable_title")}
          body={t("security.disable_body")}
          confirmLabel={t("security.disable")}
          busy={busy}
          blocked={failure.blocked}
          problem={failure.error === null ? null : <ErrorBanner error={failure.error} />}
          onCancel={() => {
            failure.clear();
            setConfirmOff(false);
          }}
          onConfirm={() => {
            void run("disable", async () => {
              await disableMfa();
              setCodes(null);
              setConfirmOff(false);
              toast("security.disabled_done");
            });
          }}
        />
      ) : null}
    </section>
  );
}

function useBackToSecurity(): () => void {
  const navigate = useNavigate();
  return () => {
    void navigate(SECURITY_PATH, { replace: true });
  };
}

/** Setup by choice, from Account security. Where policy requires MFA the API asks for a link. */
export function SecuritySetupPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { completeEnrolment } = useAuth();
  const back = useBackToSecurity();
  usePageTitle("mfa.enrol_title");
  return (
    <SetupFlow
      kind="enrol"
      askPassword
      begin={(password) => beginEnrolment("session", { password })}
      confirm={(code) => completeEnrolment("session", code)}
      onDone={back}
      cancelLabel={t("common.cancel")}
      onCancel={back}
      linkProblemLabel={t("common.back")}
      onLinkProblem={back}
      onSignInAgain={back}
    />
  );
}

export function SecurityReplacePage(): React.JSX.Element {
  const { t } = useTranslation();
  const back = useBackToSecurity();
  usePageTitle("mfa.replace_title");
  return (
    <SetupFlow
      kind="replace"
      askPassword
      begin={beginReplacement}
      confirm={confirmReplacement}
      onDone={back}
      cancelLabel={t("mfa.replace_cancel")}
      onCancel={back}
      linkProblemLabel={t("common.back")}
      onLinkProblem={back}
      onSignInAgain={back}
    />
  );
}
