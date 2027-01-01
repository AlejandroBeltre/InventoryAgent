import type React from "react";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import type { ProposalDetail } from "../api/types";
import { Banner } from "../components/Banner";
import { Dialog } from "../components/Dialog";
import { TextAreaField, TextField } from "../components/Field";
import { StepUpDialog } from "../components/StepUpDialog";
import { formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { EarlierRisks } from "./EarlierRisks";
import { Total } from "./parts";
import type { Flag } from "./risk";
import { FlagList } from "./RiskChecks";
import { needsJustification, type Decision, type Verdict } from "./useDecision";

const REASON_ID = "decision-reason";
const EFFECTS_ID = "decision-effects";

const TITLES = { approve: "proposal.approve_title", reject: "proposal.reject_title", cancel: "proposal.cancel_title", place: "proposal.place_title" } as const;
/** "Cancel" could be read as cancelling the order, so an approved order never offers it to close. */
const CLOSE = { approve: "common.cancel", reject: "common.cancel", cancel: "proposal.cancel_keep", place: "proposal.place_later" } as const;

interface DecideDialogProps {
  proposal: ProposalDetail;
  flags: readonly Flag[];
  decision: Decision;
}

/** The question, its reason, and the code when the API asks for one. Closed while nothing is decided. */
export function DecideDialog({ proposal, flags, decision }: DecideDialogProps): React.JSX.Element | null {
  const { t } = useTranslation();
  const { verdict, proving, proved, close } = decision;
  if (verdict === null) {
    return null;
  }
  return proving ? <StepUpDialog onVerified={proved} onClose={close} closeLabel={t(CLOSE[verdict])} /> : <Question key={verdict} proposal={proposal} flags={flags} decision={decision} verdict={verdict} />;
}

function Question({ proposal, flags, decision, verdict }: DecideDialogProps & { verdict: Verdict }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const online = useOnline();
  const { text, setText, problem, busy, submit, close } = decision;
  const approving = verdict === "approve";
  const risky = approving && needsJustification(proposal);
  const off = busy || !online;

  useEffect(() => {
    if (problem !== null) {
      document.getElementById(REASON_ID)?.focus();
    }
  }, [problem]);

  return (
    <Dialog titleId="decide-title" describedById={verdict === "cancel" || verdict === "place" ? EFFECTS_ID : undefined} initialFocusId={REASON_ID} onClose={close}>
      <h2 id="decide-title">{t(TITLES[verdict])}</h2>
      <dl className="facts">
        <dt>{t("field.supplier")}</dt>
        <dd>{proposal.supplier_name}</dd>
        <dt>{t("proposal.total")}</dt>
        <dd>
          <b>
            <Total value={proposal.total} currency={proposal.currency_code} />
          </b>
        </dd>
        <dt>{t("proposal.items")}</dt>
        <dd>{formatNumber(proposal.line_count, language)}</dd>
      </dl>
      {/* What makes it high risk: a check that failed or was never made does too. */}
      {risky ? <FlagList flags={flags.filter((flag) => flag.severity === "high" || flag.severity === "failed" || flag.message === null)} /> : null}
      {approving ? <EarlierRisks risks={proposal.earlier_high_risks} /> : null}
      <Effects verdict={verdict} ordered={proposal.state === "ordered"} />
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (!off) {
            submit();
          }
        }}
      >
        {verdict === "place" ? (
          <TextField id={REASON_ID} label={t("proposal.reference")} hint={t("proposal.reference_hint")} value={text} onChange={setText} error={problem} autoComplete="off" required />
        ) : (
          <TextAreaField
            id={REASON_ID}
            label={t(risky ? "proposal.justification" : "proposal.reason")}
            hint={t(risky ? "proposal.justification_hint" : verdict === "cancel" ? "proposal.cancel_reason_hint" : "proposal.reason_hint")}
            value={text}
            onChange={setText}
            error={problem}
            required
          />
        )}
        <div className="actions">
          <button type="submit" className={approving || verdict === "place" ? "btn btn-primary" : "btn btn-danger"} aria-disabled={off ? true : undefined}>
            {t(`proposal.${verdict}`)}
          </button>
          <button type="button" className="btn" aria-disabled={busy ? true : undefined} onClick={close}>
            {t(CLOSE[verdict])}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** What the decision does. */
function Effects({ verdict, ordered }: { verdict: Verdict; ordered: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  switch (verdict) {
    case "approve":
      return <p>{t("proposal.approve_note")}</p>;
    case "reject":
      return <p>{t("proposal.reject_note")}</p>;
    case "cancel":
      return <CancelEffects ordered={ordered} />;
    case "place":
      return (
        <div id={EFFECTS_ID}>
          <p>{t("proposal.place_note")}</p>
          <p>{t("proposal.place_final")}</p>
        </div>
      );
  }
}

/** What cancelling means. The system tells the supplier nothing, so a person has to. */
function CancelEffects({ ordered }: { ordered: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <div id={EFFECTS_ID}>
      {ordered ? (
        <Banner kind="warning" role="note" title={t("proposal.cancel_ordered_title")}>
          <p>{t("proposal.cancel_ordered_body")}</p>
        </Banner>
      ) : null}
      <ul className="effects">
        <li>{t("proposal.cancel_final")}</li>
        {ordered ? null : <li>{t("proposal.cancel_supplier")}</li>}
        <li>{t("proposal.cancel_again")}</li>
      </ul>
    </div>
  );
}
