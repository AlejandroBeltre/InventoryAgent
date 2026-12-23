import type React from "react";
import { useTranslation } from "react-i18next";

// Logo concept A "Stack" (owner decision, 2026-12-21): three layers, the top one in brass.
// Colours come from tokens (--brass, --text), so the mark follows light and dark.
// public/favicon.svg is the same shape with fixed colours.

export function LogoSymbol({ size = 30 }: { size?: number }): React.JSX.Element {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width={size} height={size} aria-hidden="true" focusable="false">
      <rect x="4" y="4.5" width="24" height="8" rx="2.2" style={{ fill: "var(--brass)" }} />
      <rect x="4" y="15" width="24" height="5.5" rx="2.2" style={{ fill: "var(--text)" }} />
      <rect x="4" y="23" width="24" height="5.5" rx="2.2" style={{ fill: "var(--text)" }} />
    </svg>
  );
}

/** Symbol plus the wordmark as live text (never an image of text). The wordmark hides on narrow screens. */
export function BrandMark(): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <span className="brandmark">
      <LogoSymbol />
      <span className="wm">{t("app.name")}</span>
    </span>
  );
}
