import { render } from "@testing-library/react";
import type React from "react";
import { I18nextProvider } from "react-i18next";
import { MemoryRouter } from "react-router";

import { App } from "../App";
import { createI18n } from "../i18n";
import type { Language } from "../i18n/language";
import { resources } from "../i18n";

export type Key = keyof typeof resources.en.translation;

export function copy(language: Language, key: Key): string {
  return resources[language].translation[key];
}

export async function renderApp(options: { route?: string; language?: Language } = {}): Promise<ReturnType<typeof render>> {
  const i18n = await createI18n(options.language ?? "en");
  const ui: React.JSX.Element = (
    <I18nextProvider i18n={i18n}>
      <MemoryRouter initialEntries={[options.route ?? "/"]}>
        <App />
      </MemoryRouter>
    </I18nextProvider>
  );
  return render(ui);
}
