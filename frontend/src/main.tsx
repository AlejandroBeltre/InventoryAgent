import "./mfa/linkToken"; // first: takes the one-time token out of the address bar
import "material-symbols/outlined.css";
import "./theme/tokens.css";
import "./theme/app.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { I18nextProvider } from "react-i18next";
import { BrowserRouter } from "react-router";

import { watchBrowserConnectivity } from "./api/connectivity";
import { App } from "./App";
import { createI18n } from "./i18n";
import { initTheme } from "./theme/theme";

const root = document.getElementById("root");
if (!root) {
  throw new Error("Root element #root not found");
}

initTheme();
watchBrowserConnectivity();

void createI18n().then((i18n) => {
  document.documentElement.lang = i18n.language;
  createRoot(root).render(
    <StrictMode>
      <I18nextProvider i18n={i18n}>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </I18nextProvider>
    </StrictMode>,
  );
});
