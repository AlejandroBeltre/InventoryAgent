import { ESLint } from "eslint";
import { describe, expect, test } from "vitest";

// CLAUDE.md rule 7: a literal string in JSX must fail the linter. This proves the rule is on.
describe("no hardcoded user-facing strings", () => {
  const eslint = new ESLint({ cwd: process.cwd() });

  test("literal JSX text is an error", async () => {
    const [result] = await eslint.lintText("export const A = () => <p>Hello world</p>;\n", { filePath: "src/pages/Literal.tsx" });
    expect(result?.messages.map((m) => m.ruleId)).toContain("local/no-literal-jsx");
  });

  test("a literal aria-label is an error", async () => {
    const [result] = await eslint.lintText('export const A = () => <button aria-label="Close dialog" />;\n', { filePath: "src/pages/Literal.tsx" });
    expect(result?.messages.map((m) => m.ruleId)).toContain("local/no-literal-jsx");
  });

  test("text from t() passes", async () => {
    const [result] = await eslint.lintText('export const A = ({ t }: { t: (k: string) => string }) => <p>{t("common.save")}</p>;\n', { filePath: "src/pages/Ok.tsx" });
    expect(result?.messages.filter((m) => m.ruleId === "local/no-literal-jsx")).toEqual([]);
  });
});
