import type React from "react";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";

import { Banner, ErrorCodeLine } from "../components/Banner";

const SCREENS = {
  required: { title: "mfa.link_required_title", body: "mfa.link_required_body", code: "mfa_enrolment_link_required", kind: "info" },
  invalid: { title: "mfa.link_invalid_title", body: "mfa.link_invalid_body", code: "mfa_enrolment_link_invalid", kind: "danger" },
} as const;

/**
 * Views `link_required` and `link_invalid` (flows.md "One-time link"). One text for a link that is
 * unknown, used, replaced, expired or someone else's, on purpose.
 */
export function LinkProblem({ problem, actionLabel, onAction }: { problem: keyof typeof SCREENS; actionLabel: string; onAction: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  const { title, body, code, kind } = SCREENS[problem];
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    headingRef.current?.focus();
  }, []);
  return (
    <>
      <h1 ref={headingRef} tabIndex={-1}>
        {t(title)}
      </h1>
      <Banner kind={kind} role="alert">
        <p>{t(body)}</p>
        <ErrorCodeLine code={code} />
      </Banner>
      <p className="hint">{t("mfa.link_required_help")}</p>
      <div className="actions authcenter">
        <button type="button" className="btn btn-primary" onClick={onAction}>
          {actionLabel}
        </button>
      </div>
    </>
  );
}
