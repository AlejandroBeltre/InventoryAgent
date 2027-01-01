import type React from "react";
import { useTranslation } from "react-i18next";

import type { EarlierHighRisk } from "../api/types";
import { Icon } from "../components/Icon";
import { intlLocale } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { EarlierRisks } from "./EarlierRisks";
import { SeverityBadge } from "./parts";
import { CHECK_NAMES, type Flag, type RiskSummary } from "./risk";

export function FlagList({ flags }: { flags: readonly Flag[] }): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <ul className="flags">
      {flags.map((flag) => (
        <li key={flag.key} className={`flag-${flag.severity}`}>
          <p>
            <SeverityBadge severity={flag.severity} /> <b>{t(CHECK_NAMES[flag.kind])}</b>
            {flag.itemName === null ? null : ` \u00B7 ${flag.itemName}`}
          </p>
          {flag.message === null ? null : <p>{flag.message}</p>}
        </li>
      ))}
    </ul>
  );
}

/** Every check is on the card: a box when it found something or could not run, one line for the rest. */
export function RiskChecks({ risk, earlier }: { risk: RiskSummary; earlier: readonly EarlierHighRisk[] }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const names = risk.clear.map((kind) => {
    const name = t(CHECK_NAMES[kind]);
    return name.charAt(0).toLowerCase() + name.slice(1);
  });
  return (
    <section className="card" aria-labelledby="risk-title">
      <h2 id="risk-title">{t("proposal.risk")}</h2>
      <EarlierRisks risks={earlier} />
      {risk.flags.length === 0 ? null : <FlagList flags={risk.flags} />}
      {names.length === 0 ? null : (
        <p className="clearline">
          <Icon name="check_circle" />
          <span>{t("proposal.checks_clear", { checks: new Intl.ListFormat(intlLocale(language), { type: "conjunction" }).format(names) })}</span>
        </p>
      )}
    </section>
  );
}
