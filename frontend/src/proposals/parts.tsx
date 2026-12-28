import type React from "react";
import { useTranslation } from "react-i18next";

import type { CurrencyCode, Proposal } from "../api/types";
import { Money } from "../data/cells";
import { Badge, type BadgeKind } from "../forecasts/badges";
import { amountText, totalText } from "../i18n/decimals";
import { formatDay } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import type { Severity } from "./risk";

export type ProposalState = Proposal["state"];

const STATE_KINDS: Record<ProposalState, BadgeKind> = { proposed: "info", approved: "success", ordered: "success", rejected: "danger", expired: "neutral", cancelled: "neutral" };

/** Text only, like the other plain states. */
export function StatePill({ state }: { state: ProposalState }): React.JSX.Element {
  const { t } = useTranslation();
  return <span className={`badge badge-${STATE_KINDS[state]}`}>{t(`proposal.state.${state}`)}</span>;
}

export function SeverityBadge({ severity }: { severity: Severity }): React.JSX.Element {
  const { t } = useTranslation();
  return <Badge kind={severity === "high" || severity === "failed" ? "danger" : "warning"} text={t(`proposal.severity.${severity}`)} />;
}

type RiskOf = Pick<Proposal, "risk_severity" | "medium_risk_checks" | "unchecked_risk_checks">;

/** The worst first. "No warnings" only when every check ran and found nothing. */
export function RiskPills({ proposal }: { proposal: RiskOf }): React.JSX.Element {
  const { t } = useTranslation();
  const { risk_severity: severity, unchecked_risk_checks: unchecked } = proposal;
  if (severity === null) {
    return <span className="muted">{t("proposal.no_flags")}</span>;
  }
  const warnings = proposal.medium_risk_checks - unchecked; // the API counts those not done as medium too
  return (
    <span className="pills">
      {severity === "HIGH" ? <SeverityBadge severity="high" /> : null}
      {warnings > 0 ? <Badge kind="warning" text={t("proposal.warnings", { count: warnings })} /> : null}
      {unchecked > 0 ? <Badge kind="warning" text={t("proposal.unchecked_count", { count: unchecked })} /> : null}
    </span>
  );
}

/** An amount in the currency that the order was made in, which is not always today's. */
export function Total({ value, currency }: { value: string; currency: CurrencyCode | null }): React.JSX.Element {
  const { language } = useLanguage();
  return <Money text={totalText(value, "1", language, currency)} currency={currency} />;
}

export function UnitCost({ value, currency }: { value: string; currency: CurrencyCode | null }): React.JSX.Element {
  const { language } = useLanguage();
  return <Money text={amountText(value, language, currency)} currency={currency} />;
}

const DAY_MS = 86_400_000;

/** Whole days until a moment, a started one included. 0 once it has passed. */
export function daysLeft(until: string): number {
  return Math.max(0, Math.ceil((Date.parse(until) - Date.now()) / DAY_MS));
}

export function Expiry({ at }: { at: string }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const left = daysLeft(at);
  return (
    <>
      <span className="nowrap">{formatDay(at, language)}</span>
      <span className="sub">{left === 0 ? t("proposal.state.expired") : t("proposal.days_left", { count: left })}</span>
    </>
  );
}
