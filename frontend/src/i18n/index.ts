import i18next, { type i18n as I18n } from "i18next";
import ICU from "i18next-icu";
import { initReactI18next } from "react-i18next";

import en from "../locales/en.json";
import es from "../locales/es.json";
import { intlLocale } from "./format";
import { detectInitialLanguage, type Language } from "./language";

export const resources = {
  en: { translation: en },
  es: { translation: es },
} as const;

/** A missing key is loud in the UI (never an empty string) and in the console in development. */
function missingKeyText(key: string): string {
  return `\u27E6${key}\u27E7`;
}

/** Create an i18next instance wired for flat keys and ICU messages. Used by the app and by tests. */
export async function createI18n(language: Language = detectInitialLanguage()): Promise<I18n> {
  const instance = i18next.createInstance();
  await instance
    // Counts inside a message ("48,000 rows") are written like every other number on the screen (Q9).
    .use(new ICU({ parseLngForICU: (lng: string) => intlLocale(lng as Language) }))
    .use(initReactI18next)
    .init({
      resources,
      lng: language,
      fallbackLng: false,
      supportedLngs: ["en", "es"],
      keySeparator: false,
      nsSeparator: false,
      returnNull: false,
      interpolation: { escapeValue: false },
      parseMissingKeyHandler: missingKeyText,
      react: { useSuspense: false },
    });
  return instance;
}
