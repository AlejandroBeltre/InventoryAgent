import type React from "react";
import { useEffect } from "react";
import { useLocation } from "react-router";

import { AuthProvider } from "./auth/AuthContext";
import { useLanguageEffects } from "./i18n/useLanguage";
import { clearEnrolmentLink, MFA_SETUP_PATH } from "./mfa/linkToken";
import { AppRoutes } from "./routes";
import { SessionExpiredDialog } from "./shell/SessionExpiredDialog";
import { AppErrorBoundary } from "./shell/States";

function Effects(): null {
  useLanguageEffects();
  const { pathname } = useLocation();
  useEffect(() => {
    if (pathname.replace(/\/+$/, "") !== MFA_SETUP_PATH) {
      clearEnrolmentLink(); // leaving the page forgets the one-time token
    }
  }, [pathname]);
  return null;
}

/** Providers for i18n and the router are added by the caller (main.tsx, tests). */
export function App(): React.JSX.Element {
  return (
    <AppErrorBoundary>
      <AuthProvider>
        <Effects />
        <AppRoutes />
        <SessionExpiredDialog />
      </AuthProvider>
    </AppErrorBoundary>
  );
}
