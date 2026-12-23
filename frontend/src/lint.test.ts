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

  test.each([
    ["a string in an expression container", 'export const A = () => <p>{"Hello"}</p>;\n'],
    ["a template literal child", "export const A = () => <p>{`Hello`}</p>;\n"],
    ["a ternary child", 'export const A = ({ ok }: { ok: boolean }) => <p>{ok ? "Yes" : "No"}</p>;\n'],
    ["a logical child", 'export const A = ({ ok }: { ok: boolean }) => <p>{ok && "Saved"}</p>;\n'],
    ["a ternary attribute", 'export const A = ({ ok }: { ok: boolean }) => <button aria-label={ok ? "Open" : "Close"} />;\n'],
    ["a nested ternary", 'export const A = ({ a, b }: { a: boolean; b: boolean }) => <p>{a ? "One" : b ? "Two" : null}</p>;\n'],
  ])("%s is an error", async (_name, code) => {
    const [result] = await eslint.lintText(code, { filePath: "src/pages/Literal.tsx" });
    expect(result?.messages.map((m) => m.ruleId)).toContain("local/no-literal-jsx");
  });

  test("symbols, numbers and expressions that are not strings pass", async () => {
    const code = 'export const A = ({ n, x }: { n: number; x: string }) => <p>{" "}{n}{x}{n > 1 ? x : null}*</p>;\n';
    const [result] = await eslint.lintText(code, { filePath: "src/pages/Ok.tsx" });
    expect(result?.messages.filter((m) => m.ruleId === "local/no-literal-jsx")).toEqual([]);
  });

  test("text from t() passes", async () => {
    const [result] = await eslint.lintText('export const A = ({ t }: { t: (k: string) => string }) => <p>{t("common.save")}</p>;\n', { filePath: "src/pages/Ok.tsx" });
    expect(result?.messages.filter((m) => m.ruleId === "local/no-literal-jsx")).toEqual([]);
  });
});
