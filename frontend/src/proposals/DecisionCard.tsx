import type React from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import type { ProposalDetail } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Banner } from "../components/Banner";
import { formatDateTime, formatDay, formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { Expiry, RiskPills, Total, type ProposalState } from "./parts";
import { needsJustification, type Verdict } from "./useDecision";

interface DecisionCardProps {
  proposal: ProposalDetail;
  state: ProposalState;
  /** A newer version is on its way, so nothing can be decided on this one. */
  loading: boolean;
  onDecide: (verdict: Verdict) => void;
  /** The button that downloads the order, where the API has a PDF of it. */
  pdf: React.ReactNode;
}

/** The facts of the order, and the decision: to take, taken, or why this member cannot take it. */
export function DecisionCard({ proposal, state, loading, onDecide, pdf }: DecisionCardProps): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const online = useOnline();
  const { approve_refusal: approveRefusal, reject_refusal: rejectRefusal, cancel_refusal: cancelRefusal, mark_ordered_refusal: placeRefusal, pdf_refusal: pdfRefusal } = proposal;
  const released = state === "approved" || state === "ordered";
  const off = !online || loading;
  const button = (verdict: Verdict): React.JSX.Element => (
    <button
      key={verdict}
      type="button"
      className={verdict === "approve" || verdict === "place" ? "btn btn-primary" : "btn"}
      aria-disabled={off ? true : undefined}
      onClick={() => {
        if (!off) {
          onDecide(verdict);
        }
      }}
    >
      {t(`proposal.${verdict}`)}
    </button>
  );
  return (
    <section className="card decision" aria-labelledby="decision-title">
      <h2 id="decision-title">{t("proposal.decision_title")}</h2>
      <dl className="facts">
        <dt>{t("proposal.total")}</dt>
        <dd>
          <b className="big">
            <Total value={proposal.total} currency={proposal.currency_code} />
          </b>
        </dd>
        <dt>{t("proposal.items")}</dt>
        <dd>{formatNumber(proposal.line_count, language)}</dd>
        <dt>{t("proposal.risk")}</dt>
        <dd>
          <RiskPills proposal={proposal} />
        </dd>
        <dt>{t("proposal.created")}</dt>
        <dd>
          {formatDay(proposal.created_at, language)}
          <span className="sub">{proposal.created_by.email}</span>
        </dd>
        {proposal.last_edit === null ? null : (
          <>
            <dt>{t("proposal.edited_on")}</dt>
            <dd>
              {formatDateTime(proposal.last_edit.edited_at, language)}
              <span className="sub">{proposal.last_edit.edited_by.email}</span>
            </dd>
          </>
        )}
        {state === "proposed" ? (
          <>
            <dt>{t("proposal.expires")}</dt>
            <dd>
              <Expiry at={proposal.expires_at} />
            </dd>
          </>
        ) : null}
        <Taken proposal={proposal} />
        <Placed placement={proposal.placement} />
      </dl>
      <Limits proposal={proposal} />
      {released && pdfRefusal === "proposal_inactive" ? (
        <Banner kind="warning">
          <p>{t("proposal.place_inactive")}</p>
        </Banner>
      ) : null}
      {[approveRefusal, rejectRefusal, cancelRefusal, placeRefusal, pdfRefusal].includes(null) ? (
        <div className={released ? "actions stacked" : "actions"}>
          {approveRefusal === null ? button("approve") : null}
          {rejectRefusal === null ? button("reject") : null}
          {placeRefusal === null ? button("place") : null}
          {pdfRefusal === null ? pdf : null}
          {cancelRefusal === null ? button("cancel") : null}
        </div>
      ) : null}
    </section>
  );
}

/** Under which reference it was placed. It stays after a cancellation: the buyer needs it to talk to the supplier. */
function Placed({ placement }: Pick<ProposalDetail, "placement">): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  if (placement === null) {
    return null;
  }
  return (
    <>
      <dt>{t("proposal.reference")}</dt>
      <dd>{placement.order_reference}</dd>
      <dt>{t("proposal.placed_by")}</dt>
      <dd>{placement.placed_by.email}</dd>
      <dt>{t("proposal.placed_on")}</dt>
      <dd>{formatDateTime(placement.placed_at, language)}</dd>
    </>
  );
}

/** Who decided last, when and why. An approval that no longer counts is not a decision. */
function Taken({ proposal: { cancellation, rejection, approval } }: { proposal: ProposalDetail }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const taken =
    cancellation !== null
      ? { by: "proposal.decided_by.cancelled" as const, person: cancellation.cancelled_by, at: cancellation.cancelled_at, reason: cancellation.reason, justification: "" }
      : rejection !== null
      ? { by: "proposal.decided_by.rejected" as const, person: rejection.rejected_by, at: rejection.rejected_at, reason: rejection.reason, justification: "" }
      : approval !== null && approval.voided_at === null
        ? { by: "proposal.decided_by.approved" as const, person: approval.approved_by, at: approval.approved_at, reason: approval.reason, justification: approval.justification }
        : null;
  if (taken === null) {
    return null;
  }
  return (
    <>
      <dt>{t(taken.by)}</dt>
      <dd>{taken.person.email}</dd>
      <dt>{t("proposal.decided_on")}</dt>
      <dd>{formatDateTime(taken.at, language)}</dd>
      <dt>{t(taken.justification === "" ? "proposal.reason" : "proposal.justification")}</dt>
      <dd className="written">{taken.justification === "" ? taken.reason : taken.justification}</dd>
    </>
  );
}

/** Why the member cannot approve it, in the API's order, or that a high-risk order asks for more. */
function Limits({ proposal }: { proposal: ProposalDetail }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { state } = useAuth();
  const role = state.user?.role ?? null;
  const note = (kind: "info" | "warning", text: string): React.JSX.Element => (
    <Banner kind={kind}>
      <p>{text}</p>
    </Banner>
  );
  switch (proposal.approve_refusal) {
    case "creator":
      return note("info", t("proposal.why.creator"));
    case "editor":
      return note("info", t("proposal.why.editor"));
    case "role":
      return note("info", t(proposal.edit_refusal === null ? "proposal.why.role_edit" : "proposal.why.role", { role: role === null ? "" : t(`role.${role}`) }));
    case "high_risk":
      return note("warning", t("proposal.why.elevated"));
    case "proposal_inactive":
      return note("warning", t("proposal.why.inactive"));
    case "proposal_not_waiting":
    case "proposal_expired":
      return null; // the banner of the state says it
    case null:
      return needsJustification(proposal) ? note("warning", t("proposal.risky_note")) : null;
  }
}
