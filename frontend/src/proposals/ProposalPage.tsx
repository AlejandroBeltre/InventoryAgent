import type React from "react";
import { useCallback, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useParams } from "react-router";

import { isApiError } from "../api/errors";
import { downloadOrderPdf, readProposal, type ProposalContents } from "../api/proposals";
import type { ProposalDetail } from "../api/types";
import { Banner, ErrorBanner } from "../components/Banner";
import { Icon } from "../components/Icon";
import { usePageTitle } from "../components/usePageTitle";
import { parseRecordId } from "../data/RecordScreen";
import { useLoad } from "../data/useLoad";
import { formatDay } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { DownloadButton } from "../imports/DownloadButton";
import { useDownload } from "../imports/useDownload";
import { ErrorState, LoadingState, NotFoundState } from "../shell/States";
import { DecideDialog } from "./DecideDialog";
import { DecisionCard } from "./DecisionCard";
import { SeverityBadge, StatePill, type ProposalState } from "./parts";
import { ProposalLines } from "./ProposalLines";
import { summarise } from "./risk";
import { RiskChecks } from "./RiskChecks";
import { OUTDATED_CODES, useDecision } from "./useDecision";

export function ProposalPage(): React.JSX.Element {
  const id = parseRecordId(useParams()["id"]);
  return id === null ? <NotFoundState /> : <LoadedProposal key={id} id={id} />;
}

function LoadedProposal({ id }: { id: number }): React.JSX.Element {
  const { language } = useLanguage();
  // The reasons and explanations come from the API in the language of the request.
  const load = useCallback((signal: AbortSignal) => readIn(language, id, signal), [language, id]);
  const { data, error, loading, reload } = useLoad(load);
  if (error !== null) {
    return <ErrorState error={error} onRetry={reload} />;
  }
  return data === null ? <LoadingState /> : <ProposalView contents={data} loading={loading} reload={reload} />;
}

const readIn = (_language: string, id: number, signal: AbortSignal): Promise<ProposalContents> => readProposal(id, signal);

/** Its time may have passed before the hourly job closes it. The API then refuses every decision. */
function shownState({ state, reject_refusal: refusal }: ProposalDetail): ProposalState {
  return state === "proposed" && refusal === "proposal_expired" ? "expired" : state;
}

interface ProposalViewProps {
  contents: ProposalContents;
  loading: boolean;
  reload: () => void;
}

/** One proposal: what the checks say, why each quantity, and the decision (flows.md "One proposal"). */
function ProposalView({ contents, loading, reload }: ProposalViewProps): React.JSX.Element {
  const { t } = useTranslation();
  const { state: from } = useLocation();
  const list = (from as { list?: string } | null)?.list ?? "";
  usePageTitle("proposal.title");
  const { proposal, lines } = contents;
  const risk = summarise(contents);
  const state = shownState(proposal);
  const decision = useDecision(proposal, reload);
  const { error, version } = decision.failure;
  const banner = useRef<HTMLDivElement>(null);
  const download = useDownload();
  const pdfBanner = useRef<HTMLDivElement>(null);
  const { error: pdfError, version: pdfVersion } = download.failure;

  const getPdf = async (): Promise<Blob> => {
    decision.failure.clear();
    try {
      return await downloadOrderPdf(proposal.id);
    } catch (problem) {
      if (isApiError(problem) && problem.status === 409 && problem.code !== "proposal_busy") {
        reload(); // cancelled or deactivated meanwhile: show what is true now
      }
      throw problem;
    }
  };

  useEffect(() => {
    if (version > 0) {
      banner.current?.focus();
    }
  }, [version]);

  useEffect(() => {
    if (pdfVersion > 0) {
      pdfBanner.current?.focus();
    }
  }, [pdfVersion]);

  return (
    <>
      <p className="crumb">
        <Link className="btn btn-quiet" to={`/proposals${list}`}>
          <Icon name="arrow_back" />
          {t("nav.proposals")}
        </Link>
      </p>
      <div className="pagehead">
        <h1>{proposal.supplier_name}</h1>
      </div>
      <p>
        {t("proposal.number", { id: proposal.id })}{" "}
        <span className="pills">
          <StatePill state={state} />
          {proposal.risk_severity === "HIGH" ? <SeverityBadge severity="high" /> : null}
        </span>
      </p>
      {error === null ? null : (
        <ErrorBanner ref={banner} id="decision-error" error={error}>
          {OUTDATED_CODES.has(error.code) ? (
            <p>
              <button type="button" className="btn" onClick={decision.showCurrent}>
                {t("proposal.reload")}
              </button>
            </p>
          ) : null}
        </ErrorBanner>
      )}
      {pdfError === null ? null : <ErrorBanner ref={pdfBanner} id="pdf-error" error={pdfError} />}
      <StateBanner proposal={proposal} state={state} />
      <div className="review">
        <div>
          <RiskChecks risk={risk} />
          <ProposalLines lines={lines} flags={risk.flags} currency={proposal.currency_code} cancellations={proposal.recent_cancellations} />
        </div>
        <DecisionCard
          proposal={proposal}
          state={state}
          loading={loading}
          onDecide={(verdict) => {
            download.failure.clear();
            decision.open(verdict);
          }}
          pdf={<DownloadButton download={download} label={t("proposal.download_pdf")} get={getPdf} fileName={`${t("proposal.pdf_name", { id: proposal.id })}.pdf`} />}
        />
      </div>
      <DecideDialog proposal={proposal} flags={risk.flags} decision={decision} />
    </>
  );
}

/** Cancelled by a person. When it had been placed, the items may still arrive. */
function CancelledBanner({ cancellation }: { cancellation: NonNullable<ProposalDetail["cancellation"]> }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { cancelled_by: { email }, cancelled_at: at, cancelled_from: from } = cancellation;
  const date = formatDay(at, language);
  return (
    <Banner kind={from === "ordered" ? "warning" : "info"} title={t("proposal.cancelled_person_title")}>
      <p>{t("proposal.cancelled_by_body", { user: email, date })}</p>
      <p>{t(`proposal.cancelled_from.${from}`)}</p>
    </Banner>
  );
}

/** What became of it, or that an earlier approval stopped to count. */
function StateBanner({ proposal, state }: { proposal: ProposalDetail; state: ProposalState }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { approval, cancellation, placement, state_changed_at: changed, replaced_by_run: replacedBy, expires_at: expires } = proposal;
  const title = t(`proposal.state.${state}`);
  switch (state) {
    case "approved":
      return (
        <Banner kind="success" title={title}>
          <p>{t("proposal.approved_body")}</p>
        </Banner>
      );
    case "ordered":
      return (
        <Banner kind="success" title={title}>
          {placement === null ? null : <p>{t("proposal.ordered_body", { reference: placement.order_reference })}</p>}
        </Banner>
      );
    case "expired":
      return (
        <Banner kind="warning" title={title}>
          <p>{t("proposal.expired_body", { date: formatDay(expires, language) })}</p>
        </Banner>
      );
    case "cancelled":
      if (cancellation !== null) {
        return <CancelledBanner cancellation={cancellation} />;
      }
      return (
        <Banner kind="info" title={title}>
          {replacedBy === null || changed === null ? null : <p>{t("proposal.cancelled_body", { date: formatDay(changed, language) })}</p>}
        </Banner>
      );
    case "rejected":
      return null; // the card says who, when and why
    case "proposed": {
      if (approval === null || approval.voided_at === null) {
        return null;
      }
      return (
        <Banner kind="warning" title={t("proposal.voided_title")}>
          <p>{t("proposal.voided_body", { user: approval.approved_by.email, date: formatDay(approval.approved_at, language) })}</p>
        </Banner>
      );
    }
  }
}
