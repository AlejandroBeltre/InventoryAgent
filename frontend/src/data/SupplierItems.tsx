import type React from "react";
import { useCallback, useMemo } from "react";
import { useTranslation } from "react-i18next";

import { allSupplierParts } from "../api/catalog";
import { DataTable } from "../components/DataTable";
import { useLanguage } from "../i18n/useLanguage";
import { LoadFailedBanner, LoadingState } from "../shell/States";
import { partColumns } from "./partColumns";
import { useLoad } from "./useLoad";

/** What this supplier sells, under the supplier form. Read-only; each row links to its item (flows.md S2-08 Suppliers). */
export function SupplierItems({ supplier }: { supplier: number }): React.JSX.Element {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const { data, error, loading, reload } = useLoad(
    useCallback((signal: AbortSignal) => allSupplierParts({ supplier, ordering: ["item_sku"] }, signal), [supplier]),
  );
  const columns = useMemo(() => partColumns(t, language, ["item_link", "moq", "pack", "lead_time", "unit_cost", "status"]), [t, language]);
  return (
    <section className="below" aria-labelledby="supplier-items-title">
      <h2 id="supplier-items-title">{t("suppliers.parts_title")}</h2>
      {error !== null ? (
        <LoadFailedBanner error={error} onRetry={reload} />
      ) : data === null ? (
        <LoadingState />
      ) : data.length === 0 ? (
        <p>{t("parts.empty_title")}</p>
      ) : (
        <DataTable caption={t("suppliers.parts_title")} columns={columns} rows={data} rowKey={(part) => part.id} busy={loading} />
      )}
    </section>
  );
}
