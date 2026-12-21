// Theme preference: follows the system (prefers-color-scheme) until the user picks one.
// The choice is stored on this device only (a preference, not a secret) and applied as
// data-theme on <html>; tokens.css does the rest. Reduced motion is handled in CSS.

export type ThemePreference = "system" | "light" | "dark";

const KEY = "inventory.theme";

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === "system" || value === "light" || value === "dark";
}

export function readThemePreference(): ThemePreference {
  try {
    const value = window.localStorage.getItem(KEY);
    return isThemePreference(value) ? value : "system";
  } catch {
    return "system";
  }
}

export function applyTheme(preference: ThemePreference, root: HTMLElement = document.documentElement): void {
  if (preference === "system") {
    root.removeAttribute("data-theme");
  } else {
    root.setAttribute("data-theme", preference);
  }
}

export function setThemePreference(preference: ThemePreference): void {
  try {
    if (preference === "system") {
      window.localStorage.removeItem(KEY);
    } else {
      window.localStorage.setItem(KEY, preference);
    }
  } catch {
    /* storage blocked: the theme still applies for this page view */
  }
  applyTheme(preference);
}

export function initTheme(): void {
  applyTheme(readThemePreference());
}
