import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

import localRules from "./eslint-rules/no-literal-jsx.js";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "coverage", "test-results", "playwright-report"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { globals: globals.browser },
    plugins: { "react-hooks": reactHooks },
    rules: { ...reactHooks.configs.recommended.rules },
  },
  // CLAUDE.md rule 7: no hardcoded user-facing strings. JSX text and the attributes a screen
  // reader or a tooltip would read must come from react-i18next. src/lint.test.ts proves the
  // rule fails on a literal.
  {
    files: ["src/**/*.tsx"],
    ignores: ["src/**/*.test.tsx"],
    plugins: { local: localRules },
    rules: { "local/no-literal-jsx": "error" },
  },
);
