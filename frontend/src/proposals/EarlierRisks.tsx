import type React from "react";
import { useTranslation } from "react-i18next";

import type { EarlierHighRisk } from "../api/types";
import { Banner } from "../components/Banner";
import { formatDateTime } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";
import { CHECK_NAMES } from "./risk";

/** Why the order was high risk in an earlier check, and what ended it. The API sends none while it is high risk. */
export function EarlierRisks({ risks }: { risks: readonly EarlierHighRisk[] }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  if (risks.length === 0) {
    return null;
  }
  return (
    <Banner kind="warning" role="note" title={t("proposal.earlier_title")}>
      <ul className="earlier">
        {risks.map((risk) => {
          const cleared = formatDateTime(risk.cleared_at, language);
          return (
            <li key={risk.id}>
              <p>
                <b>{t(CHECK_NAMES[risk.kind])}</b>
                {risk.item_name === null ? null : ` \u00B7 ${risk.item_name}`}
              </p>
              <p>{risk.message}</p>
              <p>
                {t("proposal.earlier_found", { found: formatDateTime(risk.found_at, language) })}
                <br />
                {risk.edited_by === null ? t("proposal.earlier_rechecked", { cleared }) : t("proposal.earlier_edited", { cleared, user: risk.edited_by.email })}
              </p>
            </li>
          );
        })}
      </ul>
    </Banner>
  );
}
