import type React from "react";
import { useTranslation } from "react-i18next";

import type { ItemForecast } from "../api/types";
import { Icon, type IconName } from "../components/Icon";
import { formatDate } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";

export type BadgeKind = "danger" | "warning" | "info" | "success" | "neutral";

const ICONS: Record<BadgeKind, IconName> = { danger: "error", warning: "warning", info: "info", success: "check_circle", neutral: "circle" };

/** What the badges need: of a list row, or of the forecast itself. */
export type Outcome = Pick<ItemForecast, "status" | "tier" | "tier_reasons" | "low_confidence" | "demoted_from" | "last_data_date">;

export function Badge({ kind, text, help }: { kind: BadgeKind; text: string; help?: string }): React.JSX.Element {
  return (
    <span className={`badge badge-${kind}`} title={help}>
      <Icon name={ICONS[kind]} />
      {text}
      {help === undefined ? null : <span className="sr-only">. {help}</span>}
    </span>
  );
}

export const TIERS = [0, 1, 2, 3] as const;
export type TierNumber = (typeof TIERS)[number];
const isTier = (value: number): value is TierNumber => TIERS.some((tier) => tier === value);

/** "Tier 1: Baseline". A tier this build has no name for fails loudly, never as another one. */
export function TierBadge({ tier }: { tier: number }): React.JSX.Element {
  const { t } = useTranslation();
  if (!isTier(tier)) {
    throw new RangeError(`Unknown tier: ${String(tier)}`);
  }
  return <Badge kind={tier === 0 ? "danger" : tier === 1 ? "warning" : "info"} text={t("badge.tier_label", { n: tier, name: t(`badge.tier.${tier}`) })} help={t(`badge.tier_help.${tier}`)} />;
}

export function NotEvaluatedBadge(): React.JSX.Element {
  const { t } = useTranslation();
  return <Badge kind="neutral" text={t("badge.not_evaluated")} />;
}

export function FailedBadge(): React.JSX.Element {
  const { t } = useTranslation();
  return <Badge kind="danger" text={t("forecast.status_failed")} />;
}

/** Everything the reader should know before using the forecast; "Up to date" when there is nothing. */
export function ForecastBadges({ forecast }: { forecast: Outcome | null }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  if (forecast === null) {
    return <NotEvaluatedBadge />;
  }
  if (forecast.status === "FAILED") {
    return <FailedBadge />;
  }
  const { status, tier, tier_reasons: reasons, demoted_from: demotedFrom, last_data_date: lastData } = forecast;
  const badges: React.JSX.Element[] = [];
  if (status === "INSUFFICIENT_DATA") {
    badges.push(
      <span key="insufficient">
        <Badge kind="danger" text={t("badge.insufficient")} help={t("badge.insufficient_help")} />
        <span className="sr-only"> {status}</span>
      </span>,
    );
  }
  if (reasons.includes("STALE_DATA")) {
    badges.push(<Badge key="stale" kind="warning" text={t("badge.stale")} help={lastData === null ? undefined : t("badge.stale_help", { date: formatDate(lastData, language) })} />);
  }
  if (demotedFrom !== null) {
    badges.push(<Badge key="demoted" kind="warning" text={t("badge.demoted", { from: demotedFrom })} />);
  }
  if (reasons.includes("INCONSISTENT_STOCK")) {
    badges.push(<Badge key="stock" kind="warning" text={t("forecast.status_stock")} help={t("forecast.status_stock_help")} />);
  }
  // Always at tier 1, and above it when no backtest supports the model.
  if (badges.length === 0 && (tier === 1 || forecast.low_confidence === true)) {
    badges.push(<Badge key="low" kind="warning" text={t("badge.low_confidence")} help={tier === 1 ? t("badge.tier_help.1") : undefined} />);
  }
  return badges.length === 0 ? <Badge kind="success" text={t("forecast.status_ok")} /> : <span className="pills">{badges}</span>;
}
