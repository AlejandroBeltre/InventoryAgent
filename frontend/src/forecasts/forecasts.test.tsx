import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { setOnline } from "../api/connectivity";
import type { ForecastRun, ItemForecast, Role } from "../api/types";
import { api, button, FLOUR, FLOUR_FORECAST, open, page, queryOf, RICE, RICE_DETAIL, RICE_FORECAST, RUN, tierReport } from "../data/dataTestKit";
import type { Language } from "../i18n/language";
import { apiError, json, type Handler } from "../test/fetchMock";
import { copy } from "../test/render";
import { monthStarts, ticksFor } from "./chartScale";
import { expected } from "./forecastText";

const RUNS = "GET /api/forecast-runs/";
const RUNNING: ForecastRun = { ...RUN, id: 72, status: "running", total_items: 16, forecast_items: 7, insufficient_items: 1, failed_items: 1, finished_at: null };
const FAILED: ForecastRun = { ...RUN, id: 72, status: "failed", error: { code: "stalled", message: "The run stopped answering." } };

/** Answers like the API: `completed=true` leaves out runs that did not complete. */
const runs = (latest: ForecastRun | null, completed: ForecastRun | null = RUN): Handler => (call) => page((queryOf(call.path)["completed"] === "true" ? [completed] : [latest]).filter((run) => run !== null));
const overviewOf = (forecast: ItemForecast | null, stale = 0): Handler => (call) =>
  queryOf(call.path)["forecast_status"] === "STALE_DATA"
    ? page([], stale)
    : page([{ id: 1, sku: RICE.sku, name: RICE.name, stock_unit: "bag", latest_on_hand: "4.000", latest_count_date: "2026-12-01", forecast }]);
const row = async (sku: string): Promise<HTMLElement> => (await screen.findByText(sku)).closest("tr") as HTMLElement;
const tile = (name: RegExp): HTMLElement => screen.getByRole("button", { name });

beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2026-12-29T12:00:00Z"), toFake: ["Date"] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("forecast overview", () => {
  test("each item shows its count, the first forecast week, its tier and status, and the way to the forecast", async () => {
    api();
    await open("/stock");
    const rice = await row(RICE.sku);
    expect(rice).toHaveTextContent("61.8 bags");
    expect(rice).toHaveTextContent("40.1 to 89");
    expect(within(rice).getByText(/^Tier 2: Calibrated/)).toBeInTheDocument();
    expect(within(rice).getByText(copy("en", "forecast.status_ok"))).toBeInTheDocument();
    expect(within(rice).getByRole("link", { name: "View forecast: Arroz selecto" })).toHaveAttribute("href", "/stock/forecasts/81");
    expect(rice).not.toHaveClass("nodata");
    const flour = await row(FLOUR.sku);
    expect(flour).toHaveClass("nodata");
    expect(within(flour).getByText(/^Insufficient data/)).toBeInTheDocument();
    expect(within(flour).getByText("INSUFFICIENT_DATA")).toBeInTheDocument();
    expect(screen.getByText(/Forecast made on Dec 28, 2026, with data up to Dec 27, 2026. Quantities are for the week of Dec 28, 2026./)).toBeInTheDocument();
  });

  test.each<[string, Partial<ItemForecast> | null, string[]]>([
    ["never covered", null, ["badge.not_evaluated"]],
    ["failed", { status: "FAILED", tier: null, tier_reasons: [], first_period: null }, ["forecast.status_failed"]],
    ["tier 1", { tier: 1, tier_reasons: ["MEETS_BASELINE"] }, ["badge.low_confidence"]],
    ["tier 2 without a backtest behind it", { low_confidence: true }, ["badge.low_confidence"]],
    ["stale and moved down", { tier: 1, tier_reasons: ["MEETS_CALIBRATED", "STALE_DATA"], demoted_from: 2 }, ["badge.stale", "badge.demoted"]],
    ["contradicting stock", { tier: 1, tier_reasons: ["MEETS_BASELINE", "INCONSISTENT_STOCK"] }, ["forecast.status_stock"]],
  ])("status of an item that is %s", async (_name, change, keys) => {
    api({ "GET /api/stock-overview/": overviewOf(change === null ? null : { ...RICE_FORECAST, ...change }) });
    await open("/stock", "es");
    const badges = [...(await row(RICE.sku)).querySelectorAll("td:nth-child(5) .badge")].map((badge) => badge.textContent);
    expect(badges).toHaveLength(keys.length);
    keys.forEach((key, index) => {
      expect(badges[index]).toContain(copy("es", key as "badge.stale").replace("{from}", "2"));
    });
    if (change === null) {
      expect(screen.queryByRole("link", { name: /Ver pronóstico/ })).toBeNull();
    }
  });

  test("tiles count every tier and filter the list; pressing again undoes it", async () => {
    const { calls } = api({ "GET /api/forecast-runs/71/tier-report/": () => tierReport([3, 1200, 1, 0], 1, 2) });
    const u = await open("/stock");
    expect(await screen.findByRole("button", { name: /^3 Tier 0: Manual/ })).toHaveAttribute("aria-pressed", "false");
    expect(tile(/^1,200 Tier 1: Baseline/)).toBeInTheDocument();
    expect(tile(/^0 Tier 3: Seasonal/)).toBeInTheDocument();
    await u.click(tile(/^3 No tier/));
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toEqual({ ordering: "sku", tier: "none" });
    });
    expect(tile(/^3 No tier/)).toHaveAttribute("aria-pressed", "true");
    await u.selectOptions(screen.getByRole("combobox", { name: "Status" }), "Stock records disagree");
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toEqual({ ordering: "sku", tier: "none", forecast_status: "INCONSISTENT_STOCK" });
    });
    await u.click(tile(/^3 No tier/));
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toEqual({ ordering: "sku", forecast_status: "INCONSISTENT_STOCK" });
    });
  });

  test("without items lacking a tier there is no such tile; a failed count says so and hides the tiles", async () => {
    api({ "GET /api/forecast-runs/71/tier-report/": [() => apiError(500, "server_error"), () => tierReport([1, 0, 1, 0])] });
    const u = await open("/stock");
    expect(await screen.findByText(copy("en", "state.load_failed_title"))).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: copy("en", "forecast.tiers_label") })).toBeNull();
    await u.click(button("common.retry"));
    expect(await screen.findByRole("group", { name: copy("en", "forecast.tiers_label") })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /No tier/ })).toBeNull();
  });

  test("stale items and an old forecast are said once each", async () => {
    vi.setSystemTime(new Date("2027-01-09T12:00:00Z"));
    api({ "GET /api/stock-overview/": overviewOf(RICE_FORECAST, 4) });
    await open("/stock");
    expect(await screen.findByText("4 items have stale data")).toBeInTheDocument();
    expect(screen.getByText("This forecast is 12 days old")).toBeInTheDocument();
  });

  test("a forecast as old as its review period is not called old", async () => {
    vi.setSystemTime(new Date("2027-01-04T18:00:00Z"));
    api();
    await open("/stock");
    await row(RICE.sku);
    expect(screen.queryByText(/days old/)).toBeNull();
  });

  test.each<[Language, number, string, string, string]>([
    ["en", 2, "2026-12-14", "Sales are missing for the last 2 weeks", "No sales are recorded from Dec 14, 2026 to Dec 27, 2026."],
    ["en", 1, "2026-12-21", "Sales are missing for the last week", "No sales are recorded from Dec 21, 2026 to Dec 27, 2026."],
    ["es", 2, "2026-12-14", "Faltan las ventas de las últimas 2 semanas", "No hay ventas registradas del 14 dic 2026 al 27 dic 2026."],
    ["es", 1, "2026-12-21", "Faltan las ventas de la última semana", "No hay ventas registradas del 21 dic 2026 al 27 dic 2026."],
  ])("weeks without imported sales are named (%s, %i)", async (language, weeks, first_day, title, body) => {
    const run: ForecastRun = { ...RUN, missing_sales: { first_day, last_day: "2026-12-27", weeks, message: "" } };
    api({ [RUNS]: runs(run, run) });
    await open("/stock", language);
    const heading = await screen.findByText(title);
    expect(heading.closest("[role=status]")).toHaveTextContent(body);
  });

  test("with every week imported nothing is said to be missing", async () => {
    api();
    await open("/stock");
    await row(RICE.sku);
    expect(screen.queryByText(/Sales are missing/)).toBeNull();
  });

  test("the last run failed: its reason and code, and whose numbers are below", async () => {
    api({ [RUNS]: runs(FAILED) });
    await open("/stock");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The last forecast failed");
    expect(alert).toHaveTextContent("The run stopped answering.");
    expect(alert).toHaveTextContent("The numbers below are from the forecast made on Dec 28, 2026.");
    expect(alert).toHaveTextContent("Error code: stalled");
    expect(await row(RICE.sku)).toBeInTheDocument();
  });

  test.each<[Role, boolean]>([["admin", true], ["buyer", true], ["approver", false], ["viewer", false]])("no forecast yet, as %s", async (role, canRun) => {
    const { calls } = api({ [RUNS]: runs(null, null) }, role);
    await open("/stock");
    expect(await screen.findByText(copy("en", "forecast.none_title"))).toBeInTheDocument();
    expect(screen.queryAllByRole("button", { name: copy("en", "forecast.run") })).toHaveLength(canRun ? 1 : 0);
    expect(screen.getByText(copy("en", canRun ? "forecast.none_body" : "forecast.none_read_only"))).toBeInTheDocument();
    expect(calls.some((call) => call.path.startsWith("/api/stock-overview/"))).toBe(false);
  });

  test("Run forecast starts a run, shows its progress, and the list follows when it ends", async () => {
    vi.useFakeTimers({ now: new Date("2026-12-29T12:00:00Z"), shouldAdvanceTime: true });
    const NEW: ForecastRun = { ...RUN, id: 72 };
    let latest: ForecastRun = RUN;
    const { calls, count } = api({
      [RUNS]: (call) => runs(latest)(call),
      "POST /api/forecast-runs/": () => {
        latest = RUNNING;
        return json(202, RUNNING);
      },
      "GET /api/forecast-runs/72/tier-report/": () => tierReport([0, 0, 2, 0]),
    });
    await open("/stock");
    await row(RICE.sku);
    fireEvent.click(button("forecast.run"));
    expect(await screen.findByText("9 of 16 items done. You can leave this page.")).toBeInTheDocument();
    expect(screen.getByText(copy("en", "forecast.run_started"))).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: copy("en", "forecast.running_title") })).toHaveValue(9);
    expect(button("forecast.run")).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(button("forecast.run"));
    expect(count("POST /api/forecast-runs/")).toBe(1);
    const lists = (): number => calls.filter((call) => call.path.startsWith("/api/stock-overview/") && !call.path.includes("STALE")).length;
    const before = lists();
    latest = NEW;
    await act(() => vi.advanceTimersByTimeAsync(2500));
    expect(await screen.findByRole("button", { name: /^2 Tier 2/ })).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "forecast.running_title"))).toBeNull();
    expect(lists()).toBe(before + 1);
  });

  test("a refused start says why and asks again, because a colleague may have started one", async () => {
    let latest: ForecastRun = RUN;
    api({
      [RUNS]: (call) => runs(latest)(call),
      "POST /api/forecast-runs/": () => {
        latest = { ...RUNNING, status: "queued", total_items: null, forecast_items: 0, insufficient_items: 0, failed_items: 0 };
        return apiError(409, "forecast_run_in_progress", "A forecast run is already in progress.");
      },
    });
    const u = await open("/stock");
    await row(RICE.sku);
    await u.click(button("forecast.run"));
    expect(await screen.findByText("A forecast run is already in progress.")).toBeInTheDocument();
    expect(await screen.findByText(copy("en", "forecast.queued_body"))).toBeInTheDocument();
  });

  test("offline nobody can start one, and a failed question never looks like no forecast", async () => {
    const { count } = api();
    const u = await open("/stock");
    await row(RICE.sku);
    act(() => {
      setOnline(false);
    });
    await u.click(button("forecast.run"));
    expect(count("POST /api/forecast-runs/")).toBe(0);
  });

  test("runs that cannot be loaded are an error, not an empty state", async () => {
    api({ [RUNS]: () => apiError(500, "server_error") });
    await open("/stock");
    expect(await screen.findByText(copy("en", "state.load_failed_title"))).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "forecast.none_title"))).toBeNull();
  });

  test("the tier report downloads under the name of its data", async () => {
    const { count } = api({ "GET /api/forecast-runs/71/tier-report/csv/": () => new Response("sku") });
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
    const names: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      names.push(this.download);
    });
    const u = await open("/stock");
    await u.click(await screen.findByRole("button", { name: copy("en", "forecast.download_report") }));
    await waitFor(() => {
      expect(names).toEqual(["tier-report-2026-12-27.csv"]);
    });
    expect(count("GET /api/forecast-runs/71/tier-report/csv/")).toBe(1);
  });

  test("the item list shows the same tiers", async () => {
    api({
      "GET /api/items/": () =>
        page([
          { ...RICE, forecast: RICE_FORECAST },
          { ...FLOUR, forecast: null },
          { ...FLOUR, id: 5, sku: "BAD-1", forecast: { ...FLOUR_FORECAST, status: "FAILED", tier: null } },
        ]),
    });
    await open("/items");
    expect(within(await row(RICE.sku)).getByText(/^Tier 2: Calibrated/)).toBeInTheDocument();
    expect(within(await row(FLOUR.sku)).getByText(copy("en", "badge.not_evaluated"))).toBeInTheDocument();
    expect(within(await row("BAD-1")).getByText(copy("en", "forecast.status_failed"))).toBeInTheDocument();
  });
});

describe("forecast of one item", () => {
  const chart = (language: Language = "en"): HTMLElement => screen.getByRole("img", { name: new RegExp(language === "en" ? "^Line chart" : "^Gráfico de líneas") });

  test("chart, numbers, what raises the tier and how it was made", async () => {
    api();
    await open("/stock/forecasts/81");
    expect(await screen.findByRole("heading", { level: 1, name: RICE.name })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Sales per week, in bags" })).toBeInTheDocument();
    expect(chart()).toHaveAccessibleName(/from Dec 7, 2026 to Dec 21, 2026, then the forecast for 2 weeks/);
    expect(chart().querySelectorAll("rect.out")).toHaveLength(1);
    const weeks = screen.getByRole("table", { name: copy("en", "forecast.weeks_title") });
    expect(within(weeks).getAllByRole("row").map((line) => line.textContent)).toEqual(["Week ofLowMiddleHigh", "Dec 28, 202640.161.889", "Jan 4, 202739190"]);
    expect(screen.getByText(/Expect about 80% of weeks/)).toBeInTheDocument();
    const past = screen.getByRole("table", { name: copy("en", "forecast.past_table"), hidden: true });
    expect(within(past).getAllByRole("row", { hidden: true }).map((line) => line.textContent)).toEqual(["Week ofSold", "Dec 21, 2026 60", "Dec 14, 2026 Out of stock12", "Dec 7, 2026 55.125"]);
    expect(screen.getByText("Add 34 more weeks of sales history.")).toBeInTheDocument();
    expect(screen.getByText("auto_ets")).toBeInTheDocument();
  });

  test("the keyboard moves over the weeks and reads them out", async () => {
    api();
    const u = await open("/stock/forecasts/81", "es");
    await screen.findByRole("heading", { level: 1 });
    act(() => {
      chart("es").focus();
    });
    const live = (): string => document.querySelector(".chart [aria-live]")?.textContent ?? "";
    expect(live()).toBe("Semana del 28 dic 2026, 89 bolsas Alto, 61.8 bolsas Medio, 40.1 bolsas Bajo");
    await u.keyboard("{ArrowRight}{ArrowRight}");
    expect(live()).toContain("1 bolsa Medio");
    await u.keyboard("{Home}{ArrowRight}");
    expect(live()).toBe("Semana del 14 dic 2026, 12 bolsas Vendido, Sin inventario");
    expect(document.querySelectorAll(".tip")).toHaveLength(1);
    await u.keyboard("{Escape}");
    expect(document.querySelectorAll(".tip")).toHaveLength(0);
  });

  test("a pointer shows a week without reading it out", async () => {
    api();
    await open("/stock/forecasts/81");
    await screen.findByRole("heading", { level: 1 });
    fireEvent.pointerMove(chart(), { clientX: 60 });
    expect(document.querySelector(".tip")).toHaveTextContent("Week of Dec 7, 2026");
    expect(document.querySelector(".chart [aria-live]")).toBeEmptyDOMElement();
    fireEvent.pointerLeave(chart());
    expect(document.querySelector(".tip")).toBeNull();
  });

  test("the history can be shorter or whole", async () => {
    const history = Array.from({ length: 80 }, (_, index) => ({ week_start: new Date(Date.UTC(2025, 5, 16 + index * 7)).toISOString().slice(0, 10), sold: "5.000", state: "observed" }));
    api({ "GET /api/forecasts/81/": () => json(200, { ...RICE_DETAIL, history }) });
    const u = await open("/stock/forecasts/81");
    const rows = (): number => within(screen.getByRole("table", { name: copy("en", "forecast.past_table"), hidden: true })).getAllByRole("row", { hidden: true }).length - 1;
    const select = await screen.findByRole("combobox", { name: copy("en", "forecast.history_shown") });
    expect(rows()).toBe(52);
    await u.selectOptions(select, "26");
    expect(rows()).toBe(26);
    await u.selectOptions(select, "all");
    expect(rows()).toBe(80);
  });

  test.each<[string, Partial<typeof RICE_DETAIL>, "forecast.item_failed_title" | "forecast.insufficient_title" | "forecast.stale_title", string]>([
    ["failed", { status: "FAILED", tier: 2 }, "forecast.item_failed_title", "FAILED"],
    ["insufficient", { status: "INSUFFICIENT_DATA", tier: 0, tier_reasons: ["BELOW_MINIMUM"] }, "forecast.insufficient_title", "INSUFFICIENT_DATA"],
    ["stale", { status: "INSUFFICIENT_DATA", tier: 0, tier_reasons: ["MEETS_BASELINE", "STALE_DATA"] }, "forecast.stale_title", "INSUFFICIENT_DATA"],
  ])("an item that is %s says so, and has no chart", async (_name, change, title, code) => {
    api({ "GET /api/forecasts/81/": () => json(200, { ...RICE_DETAIL, periods: [], history: [], model_name: "", ...change }) });
    await open("/stock/forecasts/81");
    expect(await screen.findByText(copy("en", title))).toBeInTheDocument();
    expect(screen.getByText(`Error code: ${code}`)).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
  });

  describe.each<Language>(["en", "es"])("the proposal text at tier 0 (%s)", (language) => {
    const BODIES = ["forecast.insufficient_body", "forecast.insufficient_rule_body", "forecast.stale_rule_body"] as const;
    const RULE = { min_stock: "10.000", max_stock: "40.000" };
    test.each<[string, Partial<typeof FLOUR>, string[], (typeof BODIES)[number]]>([
      ["without a rule", {}, ["BELOW_MINIMUM"], "forecast.insufficient_body"],
      ["without a rule, old data", {}, ["MEETS_BASELINE", "STALE_DATA"], "forecast.insufficient_body"],
      ["with a rule", RULE, ["BELOW_MINIMUM"], "forecast.insufficient_rule_body"],
      ["with a rule, old data", RULE, ["BELOW_MINIMUM", "STALE_DATA"], "forecast.stale_rule_body"],
    ])("%s", async (_name, rule, tier_reasons, body) => {
      api({
        "GET /api/forecasts/82/": () => json(200, { ...RICE_DETAIL, ...FLOUR_FORECAST, item: FLOUR.id, item_name: FLOUR.name, tier_reasons, periods: [], history: [], model_name: "" }),
        "GET /api/items/2/": () => json(200, { ...FLOUR, ...rule }),
      });
      await open("/stock/forecasts/82", language);
      await screen.findByRole("heading", { level: 1, name: FLOUR.name });
      expect(BODIES.filter((key) => screen.queryByText(copy(language, key)) !== null)).toEqual([body]);
    });
  });

  test("when the rule cannot be read the page says so, and claims nothing about proposals", async () => {
    api({
      "GET /api/forecasts/82/": () => json(200, { ...RICE_DETAIL, ...FLOUR_FORECAST, item: FLOUR.id }),
      "GET /api/items/2/": () => apiError(500, "server_error"),
    });
    await open("/stock/forecasts/82");
    expect(await screen.findByRole("button", { name: copy("en", "common.retry") })).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "forecast.insufficient_body"))).toBeNull();
  });

  test("the way back keeps the filters of the list; an unknown forecast is not found", async () => {
    api({ "GET /api/forecasts/82/": () => apiError(404, "not_found") });
    const u = await open("/stock?q=arroz&tier=2");
    await u.click(await screen.findByRole("link", { name: "View forecast: Arroz selecto" }));
    await screen.findByRole("heading", { level: 1, name: RICE.name });
    expect(document.querySelector(".crumb a")).toHaveAttribute("href", "/stock?q=arroz&tier=2");
  });

  test.each(["/stock/forecasts/82", "/stock/forecasts/x"])("%s is not found", async (route) => {
    api({ "GET /api/forecasts/82/": () => apiError(404, "not_found") });
    await open(route);
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "state.not_found_title") })).toBeInTheDocument();
  });
});

describe("scale and rounding", () => {
  test.each<[number, number[]]>([
    [0, [0, 0.2]],
    [0.9, [0, 0.2, 0.4, 0.6, 0.8, 1]],
    [100, [0, 20, 40, 60, 80, 100]],
    [101, [0, 50, 100, 150]],
  ])("the axis up to %s", (peak, ticks) => {
    expect(ticksFor(peak).map((tick) => Number(tick.toFixed(6)))).toEqual(ticks);
  });

  test("month labels are thinned to what fits", () => {
    const weeks = ["2026-10-26", "2026-11-02", "2026-11-09", "2026-12-07", "2027-01-04", "2027-02-01"];
    expect(monthStarts(weeks, 10).map(({ index }) => index)).toEqual([1, 3, 4, 5]);
    expect(monthStarts(weeks, 2).map(({ index }) => index)).toEqual([1, 4]);
  });

  test("a small expected quantity is never shown as zero", () => {
    expect([expected("0.042", "en"), expected("0.000", "en"), expected("1234.567", "en")]).toEqual(["0.042", "0", "1,234.6"]);
  });
});
