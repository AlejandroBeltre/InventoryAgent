// Which language the UI starts in, and where a choice is remembered.
//
// Order: the choice this user made on this device (per user id, once signed in), then the last
// choice on this device, then navigator.languages, then Spanish (the product's default market).
// The backend has no endpoint to WRITE the user's locale yet (FR-G5, api-needs N1), so the choice
// is kept in localStorage only. The value is a language code, not a secret.

export const SUPPORTED_LANGUAGES = ["en", "es"] as const;
export type Language = (typeof SUPPORTED_LANGUAGES)[number];
export const DEFAULT_LANGUAGE: Language = "es";

const DEVICE_KEY = "inventory.language";
const userKey = (userId: string | number): string => `inventory.language.user.${String(userId)}`;

export function isLanguage(value: unknown): value is Language {
  return value === "en" || value === "es";
}

function read(key: string): Language | null {
  try {
    const value = window.localStorage.getItem(key);
    return isLanguage(value) ? value : null;
  } catch {
    return null; // storage blocked: the choice simply is not remembered
  }
}

function write(key: string, language: Language): void {
  try {
    window.localStorage.setItem(key, language);
  } catch {
    /* storage blocked: the choice is not remembered, the UI still switches */
  }
}

export function fromNavigator(languages: readonly string[]): Language | null {
  for (const tag of languages) {
    const base = tag.toLowerCase().split("-")[0];
    if (isLanguage(base)) {
      return base;
    }
  }
  return null;
}

export function detectInitialLanguage(): Language {
  const navigatorLanguages =
    typeof navigator === "undefined" ? [] : (navigator.languages.length > 0 ? navigator.languages : [navigator.language]);
  return read(DEVICE_KEY) ?? fromNavigator(navigatorLanguages) ?? DEFAULT_LANGUAGE;
}

export function savedLanguageForUser(userId: string | number): Language | null {
  return read(userKey(userId));
}

export function rememberLanguage(language: Language, userId: string | number | null): void {
  write(DEVICE_KEY, language);
  if (userId !== null) {
    write(userKey(userId), language);
  }
}
