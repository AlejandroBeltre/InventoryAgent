import { screen, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { CurrencyCode } from "../api/types";
import type { Language } from "../i18n/language";
import { json, tokenBody, user } from "../test/fetchMock";
import { copy } from "../test/render";
import { api, button, control, open, PURCHASE } from "./dataTestKit";

afterEach(() => {
  vi.unstubAllGlobals();
});

function apiWith(currency: CurrencyCode | null, routes: Parameters<typeof api>[0] = {}): ReturnType<typeof api> {
  const me = user({ tenant: { id: 1, name: "Distribuidora Costa Norte", slug: "costa-norte", currency_code: currency } });
  return api({ "POST /api/auth/token/refresh/": () => json(200, tokenBody("boot-access", me)), "GET /api/auth/me/": () => json(200, me), ...routes });
}

describe("the organisation's currency (S2-34)", () => {
  test.each<[Language, CurrencyCode, string, string]>([
    ["en", "DOP", "$0.10 DOP", "$0.30 DOP"],
    ["es", "DOP", "$0.10 DOP", "$0.30 DOP"],
    ["en", "USD", "$0.10 USD", "$0.30 USD"],
    ["es", "EUR", "€0.10 EUR", "€0.30 EUR"],
  ])("in %s, %s: the money sign, and its name in small text, on costs and totals", async (language, currency, cost, total) => {
    apiWith(currency);
    await open("/purchases", language);
    const row = within((await screen.findByText("ARR-001")).closest("tr") as HTMLElement);
    const cells = row.getAllByRole("cell").map((cell) => cell.textContent);
    expect(cells).toContain(cost);
    expect(cells).toContain(total);
    expect(row.getAllByText(currency).map((element) => element.tagName)).toEqual(["SMALL", "SMALL"]);
  });

  test("a cost field names the currency and still sends only the number", async () => {
    const { calls } = apiWith("DOP", { "PATCH /api/purchases/31/": () => json(200, PURCHASE) });
    const u = await open("/purchases/31");
    const cost = await screen.findByLabelText(/^Unit cost/);
    expect(cost).toHaveAccessibleDescription(expect.stringContaining("DOP") as string);
    await u.clear(cost);
    await u.type(cost, "2.5");
    await u.click(button("common.save"));
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ unit_cost: "2.5" });
  });

  test("without a chosen currency no sign is guessed", async () => {
    apiWith(null);
    await open("/purchases");
    await screen.findByText("ARR-001");
    expect(screen.getByText("0.10")).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/[$€]|DOP|USD/);
  });
});

test.each([
  ["/sales/new", "field.unit_price"],
  ["/purchases/new", "field.unit_cost"],
  ["/supplier-parts/new", "field.unit_cost"],
] as const)("%s names the currency beside its amount", async (route, label) => {
  apiWith("EUR");
  await open(route);
  await screen.findByRole("button", { name: copy("en", "common.save") });
  expect(control(label)).toHaveAccessibleDescription(expect.stringContaining("EUR") as string);
});
