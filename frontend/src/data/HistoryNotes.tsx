import type React from "react";
import { useCallback } from "react";
import { useTranslation } from "react-i18next";

import { allLocations } from "../api/catalog";
import { LoadFailedBanner } from "../shell/States";
import { useLoad } from "./useLoad";

/** Which location the records belong to and, on lists, how a record is removed (flows.md Q14). */
export function HistoryNotes({ deletion = false }: { deletion?: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  const { data, error, reload } = useLoad(useCallback((signal: AbortSignal) => allLocations(signal), []));
  const location = data?.find((candidate) => candidate.is_default);
  return (
    <div className="notes">
      {error === null ? null : <LoadFailedBanner error={error} onRetry={reload} />}
      {location === undefined ? null : <p className="hint">{t("common.default_location_note", { location: location.name })}</p>}
      {deletion ? <p className="hint">{t("common.deletion_policy")}</p> : null}
    </div>
  );
}
