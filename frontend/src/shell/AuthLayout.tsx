import type React from "react";
import { useRef } from "react";
import { useTranslation } from "react-i18next";
import { useLocation } from "react-router";

import { LanguageSwitch } from "../components/LanguageSwitch";
import { BrandMark } from "../components/Logo";
import { OfflineBanner } from "./Connectivity";
import { useFocusMainOnNavigate } from "./useFocusMain";

/** Centered card for login, reset, password change and the no-organisation state (login.html). */
export function AuthLayout({ wide, children }: { wide?: boolean; children: React.ReactNode }): React.JSX.Element {
  const { t } = useTranslation();
  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  useFocusMainOnNavigate(mainRef, location.pathname);
  return (
    <>
      <a className="skip" href="#main">
        {t("a11y.skip_to_content")}
      </a>
      <main id="main" tabIndex={-1} className="centerpage" ref={mainRef}>
        <div className={wide === true ? "authcard wide" : "authcard"}>
          <OfflineBanner />
          <div className="card">
            <div className="authtop">
              <span className="brand">
                <BrandMark />
              </span>
              <LanguageSwitch />
            </div>
            {children}
          </div>
        </div>
      </main>
    </>
  );
}
