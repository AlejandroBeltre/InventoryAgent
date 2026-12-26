import type React from "react";
import { useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useNavigate } from "react-router";

import { beginEnrolment, type EnrolmentAuth } from "../api/mfa";
import { useAuth } from "../auth/AuthContext";
import { MfaCodeForm } from "../components/MfaCodeForm";
import { SignInForm } from "../components/SignInForm";
import { usePageTitle } from "../components/usePageTitle";
import { getEnrolmentLink, subscribeToEnrolmentLink } from "../mfa/linkToken";
import { SetupFlow } from "../mfa/SetupFlow";

type Stage = { name: "sign_in" } | { name: "verify"; challenge: string } | { name: "setup"; auth: EnrolmentAuth };

/**
 * /mfa-setup#token=...: the page an administrator's one-time link opens (flows.md "One-time link").
 * Always a fresh sign-in, even when someone is signed in on this browser.
 */
export function MfaSetupPage(): React.JSX.Element {
  const link = useSyncExternalStore(subscribeToEnrolmentLink, getEnrolmentLink);
  const [opened, setOpened] = useState({ link, count: 0 });
  if (opened.link !== link) {
    setOpened({ link, count: opened.count + 1 }); // another link was opened in this tab
  }
  return link === null ? <Navigate to="/login" replace /> : <LinkFlow key={opened.count} token={link.token} />;
}

function LinkFlow({ token }: { token: string }): React.JSX.Element {
  const { t } = useTranslation();
  const { state, login, completeEnrolment, clearNotice } = useAuth();
  const navigate = useNavigate();
  const [stage, setStage] = useState<Stage>({ name: "sign_in" });
  /** This page signed the member in. From then on a logout in another tab closes it. */
  const [signedIn, setSignedIn] = useState(false);
  usePageTitle("mfa.enrol_title");

  if (signedIn && state.status === "anonymous") {
    return <Navigate to="/login" replace />;
  }
  const leave = (to: string): void => {
    clearNotice();
    void navigate(to, { replace: true });
  };
  const signIn = async (email: string, password: string): Promise<void> => {
    const outcome = await login(email, password);
    if (outcome.kind === "mfa_required") {
      setStage({ name: "verify", challenge: outcome.challenge }); // already set up: the link is not used
    } else if (outcome.kind === "mfa_enrollment_required") {
      setStage({ name: "setup", auth: { challenge: outcome.challenge } });
    } else if (outcome.user.state === "no_active_tenant") {
      leave("/no-organisation");
    } else {
      setSignedIn(true); // optional for this member: signing in did not use the link
      setStage({ name: "setup", auth: "session" });
    }
  };
  const restart = (): void => {
    setStage({ name: "sign_in" });
  };

  if (stage.name === "verify") {
    return (
      <MfaCodeForm
        challenge={stage.challenge}
        onSignedIn={() => {
          leave("/");
        }}
        onBack={restart}
      />
    );
  }
  if (stage.name === "setup") {
    const { auth } = stage;
    const optional = auth === "session";
    return (
      <SetupFlow
        kind="enrol"
        askPassword={optional}
        onChallenge={!optional}
        begin={(password) => beginEnrolment(auth, optional ? { password, enrolment_link: token } : { enrolment_link: token })}
        confirm={async (code) => {
          const codes = await completeEnrolment(auth, code);
          setSignedIn(true);
          return codes;
        }}
        onDone={() => {
          leave("/");
        }}
        cancelLabel={optional ? t("common.cancel") : t("mfa.cancel")}
        onCancel={() => {
          leave(optional ? "/" : "/login");
        }}
        linkProblemLabel={t("mfa.back_to_signin")}
        onLinkProblem={() => {
          leave("/login");
        }}
        onSignInAgain={restart}
      />
    );
  }
  return (
    <>
      <h1>{t("mfa.link_signin_title")}</h1>
      <p>{t("mfa.link_signin_body")}</p>
      <SignInForm idPrefix="link" waiting={state.status === "booting"} onSubmit={signIn} />
    </>
  );
}
