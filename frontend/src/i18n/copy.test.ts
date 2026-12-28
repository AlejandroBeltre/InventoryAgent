import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

import { IntlMessageFormat } from "intl-messageformat";
import { describe, expect, test } from "vitest";

import en from "../locales/en.json";
import es from "../locales/es.json";
import { createI18n } from "./index";

const enCopy: Record<string, string> = en;
const esCopy: Record<string, string> = es;
const srcDir = resolve(process.cwd(), "src");

// Element types of the ICU AST (0 literal, 1 argument, 2 number, 3 date, 4 time, 5 select, 6 plural, 7 pound).
interface IcuNode {
  type: number;
  value?: string;
  options?: Record<string, { value: IcuNode[] }>;
}

function placeholders(message: string): Set<string> {
  const names = new Set<string>();
  const walk = (nodes: IcuNode[]): void => {
    for (const node of nodes) {
      if (node.type >= 1 && node.type <= 6 && node.type !== 7 && node.value !== undefined) {
        names.add(node.value);
      }
      if (node.options !== undefined) {
        for (const option of Object.values(node.options)) {
          walk(option.value);
        }
      }
    }
  };
  walk(new IntlMessageFormat(message, "en").getAst() as unknown as IcuNode[]);
  return names;
}

function pluralForms(message: string): string[] {
  const forms: string[] = [];
  const walk = (nodes: IcuNode[]): void => {
    for (const node of nodes) {
      if (node.type === 6 && node.options !== undefined) {
        forms.push(...Object.keys(node.options));
      }
      if (node.options !== undefined) {
        for (const option of Object.values(node.options)) {
          walk(option.value);
        }
      }
    }
  };
  walk(new IntlMessageFormat(message, "en").getAst() as unknown as IcuNode[]);
  return forms;
}

describe("copy files", () => {
  test("en and es have identical key sets", () => {
    const onlyEn = Object.keys(enCopy).filter((key) => !(key in esCopy));
    const onlyEs = Object.keys(esCopy).filter((key) => !(key in enCopy));
    expect({ onlyEn, onlyEs }).toEqual({ onlyEn: [], onlyEs: [] });
  });

  test("no value is empty and every message is valid ICU", () => {
    for (const [language, copy] of [["en", enCopy], ["es", esCopy]] as const) {
      for (const [key, value] of Object.entries(copy)) {
        expect(value.trim(), `${language} ${key} is empty`).not.toBe("");
        expect(() => new IntlMessageFormat(value, language), `${language} ${key} is not valid ICU`).not.toThrow();
      }
    }
  });

  test("identical placeholders in both languages", () => {
    const mismatches: string[] = [];
    for (const key of Object.keys(enCopy)) {
      const a = [...placeholders(enCopy[key] as string)].sort().join(",");
      const b = [...placeholders(esCopy[key] as string)].sort().join(",");
      if (a !== b) {
        mismatches.push(`${key}: en {${a}} es {${b}}`);
      }
    }
    expect(mismatches).toEqual([]);
  });

  test("plurals use only one and other (copy/README.md)", () => {
    for (const copy of [enCopy, esCopy]) {
      for (const [key, value] of Object.entries(copy)) {
        for (const form of pluralForms(value)) {
          expect(["one", "other"], key).toContain(form);
        }
      }
    }
  });

  test("keys are flat and never mockup-only", () => {
    expect(Object.keys(enCopy).filter((key) => key.startsWith("mock."))).toEqual([]);
  });

  test("frontend copy equals docs/design/copy when the design package is present", () => {
    const designDir = resolve(srcDir, "..", "..", "docs", "design", "copy");
    if (!existsSync(join(designDir, "en.json"))) {
      return; // built outside the monorepo: nothing to compare
    }
    expect(enCopy).toEqual(JSON.parse(readFileSync(join(designDir, "en.json"), "utf8")));
    expect(esCopy).toEqual(JSON.parse(readFileSync(join(designDir, "es.json"), "utf8")));
  });
});

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      return name === "locales" || name === "test" ? [] : sourceFiles(full);
    }
    return /\.(ts|tsx)$/.test(name) && !/\.test\.(ts|tsx)$/.test(name) && !name.endsWith(".d.ts") ? [full] : [];
  });
}

describe("copy keys used in code", () => {
  const areas = "app|a11y|common|role|nav|shell|user|lang|state|err|auth|pw|tenant|mfa|email|field|hint|val|dialog|toast|history|items|parts|suppliers|sales|purch|stock|source|reason|import|badge|forecast|banner|security|stepup|team|proposal";
  const literalKey = new RegExp(`["'\`]((?:${areas})\\.[a-z0-9_.]+)["'\`]`, "g");

  test("every key literal in src exists in both languages", () => {
    const missing: string[] = [];
    for (const file of sourceFiles(srcDir)) {
      for (const match of readFileSync(file, "utf8").matchAll(literalKey)) {
        const key = match[1] as string;
        if (!(key in enCopy) || !(key in esCopy)) {
          missing.push(`${file.replace(srcDir, "")}: ${key}`);
        }
      }
    }
    expect(missing).toEqual([]);
  });

  test("the scan finds the keys the screens use (guards against a broken regex)", () => {
    const found = new Set<string>();
    for (const file of sourceFiles(srcDir)) {
      for (const match of readFileSync(file, "utf8").matchAll(literalKey)) {
        found.add(match[1] as string);
      }
    }
    expect(found.size).toBeGreaterThan(40);
    expect(found).toContain("auth.login_title");
    expect(found).toContain("err.login_failed");
  });
});

describe("plural and placeholder rendering", () => {
  test.each([
    ["en", 0, "0 results"],
    ["en", 1, "1 result"],
    ["en", 5, "5 results"],
  ] as const)("common.results in %s for %i", async (language, count, expected) => {
    const i18n = await createI18n(language);
    expect(i18n.t("common.results", { count })).toBe(expected);
  });

  test.each([
    [0, "0 resultados"],
    [1, "1 resultado"],
    [2, "2 resultados"],
  ] as const)("common.results in es for %i", async (count, expected) => {
    const i18n = await createI18n("es");
    expect(i18n.t("common.results", { count })).toBe(expected);
  });

  test("lockout and rate limit copy renders numbers", async () => {
    const i18n = await createI18n("en");
    expect(i18n.t("err.account_locked", { minutes: 1 })).toContain("1 minute.");
    expect(i18n.t("err.account_locked", { minutes: 15 })).toContain("15 minutes.");
    expect(i18n.t("err.rate_limited", { seconds: 30 })).toContain("30 seconds");
    expect(i18n.t("auth.reset_sent_body", { hours: 1 })).toContain("1 hour.");
  });

  test("a missing key is visible, never blank", async () => {
    const i18n = await createI18n("en");
    expect(i18n.t("nope.nothing" as never)).toBe("\u27E6nope.nothing\u27E7");
  });
});
