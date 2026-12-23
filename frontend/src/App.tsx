import type React from "react";

import { AuthProvider } from "./auth/AuthContext";
import { useLanguageEffects } from "./i18n/useLanguage";
import { AppRoutes } from "./routes";
import { SessionExpiredDialog } from "./shell/SessionExpiredDialog";
import { AppErrorBoundary } from "./shell/States";

function Effects(): null {
  useLanguageEffects();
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
