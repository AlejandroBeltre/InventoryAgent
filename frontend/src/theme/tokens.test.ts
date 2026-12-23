import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, test } from "vitest";

import { CONTRAST_PAIRS } from "./contrastPairs";
import tokens from "./tokens.json";

type Palette = Record<string, string>;
const palettes: Record<"light" | "dark", Palette> = tokens.color;
const themeDir = join(process.cwd(), "src", "theme");
const css = readFileSync(join(themeDir, "tokens.css"), "utf8");

function channel(value: number): number {
  const c = value / 255;
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  const n = Number.parseInt(hex.slice(1), 16);
  return 0.2126 * channel((n >> 16) & 255) + 0.7152 * channel((n >> 8) & 255) + 0.0722 * channel(n & 255);
}

export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

describe("WCAG contrast (docs/design/accessibility.md, recomputed from tokens.json)", () => {
  test("the pair list covers both themes", () => {
    expect(CONTRAST_PAIRS.filter((p) => p.theme === "light").length).toBeGreaterThanOrEqual(30);
    expect(CONTRAST_PAIRS.filter((p) => p.theme === "dark").length).toBeGreaterThanOrEqual(30);
  });

  test("the known ratio of the primary button is reproduced (guards the formula)", () => {
    expect(contrast("#FFFFFF", "#2547C0")).toBeCloseTo(7.66, 1);
  });

  test.each(CONTRAST_PAIRS.map((p) => [`${p.theme}: ${p.fg} on ${p.bg} (${p.use})`, p] as const))("%s", (_name, pair) => {
    const palette = palettes[pair.theme];
    const fg = palette[pair.fg];
    const bg = palette[pair.bg];
    expect(fg, `token ${pair.fg} missing in ${pair.theme}`).toBeDefined();
    expect(bg, `token ${pair.bg} missing in ${pair.theme}`).toBeDefined();
    expect(contrast(fg as string, bg as string)).toBeGreaterThanOrEqual(pair.min);
  });
});

function declarations(block: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const match of block.matchAll(/--([a-z0-9-]+):\s*([^;]+);/g)) {
    out[match[1] as string] = (match[2] as string).trim();
  }
  return out;
}

function blockAfter(marker: string): string {
  const start = css.indexOf(marker);
  expect(start, `${marker} not found in tokens.css`).toBeGreaterThanOrEqual(0);
  const open = css.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < css.length; i += 1) {
    if (css[i] === "{") depth += 1;
    if (css[i] === "}") {
      depth -= 1;
      if (depth === 0) return css.slice(open + 1, i);
    }
  }
  throw new Error("unbalanced braces");
}

describe("tokens.css matches tokens.json", () => {
  const lightVars = declarations(blockAfter(":root {"));
  const darkExplicit = declarations(blockAfter('[data-theme="dark"] {'));
  const darkSystem = declarations(blockAfter("@media (prefers-color-scheme: dark)"));

  test.each(Object.entries(palettes.light))("light --%s", (name, value) => {
    expect(lightVars[name]).toBe(value);
  });
  test.each(Object.entries(palettes.dark))("dark (explicit) --%s", (name, value) => {
    expect(darkExplicit[name]).toBe(value);
  });
  test.each(Object.entries(palettes.dark))("dark (system) --%s", (name, value) => {
    expect(darkSystem[name]).toBe(value);
  });

  test("one control height, compact density, focus ring and reduced motion exist", () => {
    expect(lightVars["control-height"]).toBe(tokens.size.controlHeight);
    expect(css).toContain('[data-density="compact"] { --row-h: 36px; --control-height: 34px; }');
    expect(lightVars["focus-width"]).toBe(tokens.focus.width);
    expect(css).toContain("prefers-reduced-motion: reduce");
    expect(css).toContain("prefers-color-scheme: dark");
  });

  test("type, spacing and radius scales match", () => {
    for (const [k, v] of Object.entries(tokens.fontSize)) expect(lightVars[`fs-${k}`]).toBe(v);
    for (const [k, v] of Object.entries(tokens.spacing)) expect(lightVars[`sp-${k}`]).toBe(v);
    for (const [k, v] of Object.entries(tokens.radius)) expect(lightVars[`radius-${k}`]).toBe(v);
  });

  test("components take every control height from the one token", () => {
    const app = readFileSync(join(themeDir, "app.css"), "utf8");
    expect(app).toMatch(/\.btn \{[^}]*height: var\(--control-height\)/);
    expect(app).toMatch(/\.input[^{]*\{[^}]*height: var\(--control-height\)/);
    expect(app).not.toMatch(/\.btn[^{]*\{[^}]*height: \d+px/);
  });
});
