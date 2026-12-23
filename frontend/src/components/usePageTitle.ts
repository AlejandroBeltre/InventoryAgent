import type { ParseKeys } from "i18next";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";

/** Document title is "Page · App name" (flows.md). Takes a copy key so the title follows the language. */
export function usePageTitle(titleKey: ParseKeys): void {
  const { t } = useTranslation();
  const title = t(titleKey);
  const app = t("app.name");
  useEffect(() => {
    document.title = `${title} \u00B7 ${app}`;
  }, [title, app]);
}
