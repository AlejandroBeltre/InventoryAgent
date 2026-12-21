import { useCallback, useEffect } from "react";
import { useTranslation } from "react-i18next";

import { useAuth } from "../auth/AuthContext";
import { isLanguage, rememberLanguage, savedLanguageForUser, type Language } from "./language";

/** Current UI language and a setter that also remembers the choice (per user when signed in). */
export function useLanguage(): { language: Language; setLanguage: (language: Language) => void } {
  const { i18n } = useTranslation();
  const { state } = useAuth();
  const userId = state.user?.id ?? null;
  const language: Language = isLanguage(i18n.language) ? i18n.language : "es";

  const setLanguage = useCallback(
    (next: Language): void => {
      rememberLanguage(next, userId);
      void i18n.changeLanguage(next);
    },
    [i18n, userId],
  );

  return { language, setLanguage };
}

/** Keeps <html lang> in step with the UI language and applies a signed-in user's saved choice. */
export function useLanguageEffects(): void {
  const { i18n } = useTranslation();
  const { state } = useAuth();
  const userId = state.user?.id ?? null;

  useEffect(() => {
    document.documentElement.lang = i18n.language;
    const onChange = (lng: string): void => {
      document.documentElement.lang = lng;
    };
    i18n.on("languageChanged", onChange);
    return () => {
      i18n.off("languageChanged", onChange);
    };
  }, [i18n]);

  useEffect(() => {
    if (userId === null) {
      return;
    }
    const saved = savedLanguageForUser(userId);
    if (saved !== null && saved !== i18n.language) {
      void i18n.changeLanguage(saved);
    }
  }, [userId, i18n]);
}
