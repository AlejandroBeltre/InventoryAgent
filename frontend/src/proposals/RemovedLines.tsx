import type React from "react";
import { useTranslation } from "react-i18next";

import type { RemovedLine } from "../api/types";
import { quantityText } from "../i18n/decimals";
import { useLanguage } from "../i18n/useLanguage";

/** What a person took out of the order. Such an item may run out, so whoever decides has to see it. */
export function RemovedLines({ lines }: { lines: readonly RemovedLine[] }): React.JSX.Element | null {
  const { t } = useTranslation();
  const { language } = useLanguage();
  if (lines.length === 0) {
    return null;
  }
  return (
    <section className="card" aria-labelledby="removed-title">
      <h2 id="removed-title">{t("proposal.removed_title")}</h2>
      <p>{t("proposal.removed_body")}</p>
      <ul className="lines">
        {lines.map((line) => (
          <li key={line.id} className="line">
            <div className="linename">
              <h3>{line.item_name}</h3>
              <p>
                <span className="mono">{line.item_sku}</span>{" "}
                {t("proposal.edit_proposed", { quantity: quantityText(t, language, line.proposed_quantity, line.stock_unit) })}
              </p>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
