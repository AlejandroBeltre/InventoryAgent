import type React from "react";
import { useTranslation } from "react-i18next";

import { useLanguage } from "../i18n/useLanguage";
import { Icon } from "./Icon";

/** Language codes are not language: shown as-is in both UI languages (Q13). */
const CODE = { en: "EN", es: "ES" } as const;

/** EN | ES toggle (open question Q13): short labels, each with lang and the full language name. */
export function LanguageSwitch(): React.JSX.Element {
  const { t } = useTranslation();
  const { language, setLanguage } = useLanguage();
  return (
    <div className="seg" role="group" aria-label={t("user.language")}>
      <Icon name="language" />
      <button
        type="button"
        lang="en"
        aria-pressed={language === "en"}
        aria-label={t("lang.en")}
        title={t("lang.en")}
        onClick={() => {
          setLanguage("en");
        }}
      >
        {CODE.en}
      </button>
      <button
        type="button"
        lang="es"
        aria-pressed={language === "es"}
        aria-label={t("lang.es")}
        title={t("lang.es")}
        onClick={() => {
          setLanguage("es");
        }}
      >
        {CODE.es}
      </button>
    </div>
  );
}
