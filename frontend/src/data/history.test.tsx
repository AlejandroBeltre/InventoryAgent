import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { Language } from "../i18n/language";
import { apiError, json } from "../test/fetchMock";
import { copy } from "../test/render";
import { ADJUSTMENT, api, button, control, COUNT, FLOUR, invalid, open, page, PART, PURCHASE, queryOf, SALE, STOCKOUT } from "./dataTestKit";

afterEach(() => {
  vi.unstubAllGlobals();
});

const setDate = (element: HTMLElement, value: string): void => {
  fireEvent.change(element, { target: { value } });
};
const rowOf = async (text: string): Promise<ReturnType<typeof within>> => within((await screen.findByText(text)).closest("tr") as HTMLElement);

describe("sales", () => {
  test("newest first, half a bag in the plural, no price is a dash, and no delete", async () => {
    const { calls } = api();
    await open("/sales");
    const row = await rowOf("Dec 3, 2026");
    expect(row.getByText("0.5 bags")).toBeInTheDocument();
    expect(row.getByText("\u2014")).toBeInTheDocument();
    expect(queryOf(calls.find((c) => c.path.startsWith("/api/sales/"))?.path ?? "")).toEqual({ ordering: "-date" });
    expect(await screen.findByText(/default location \(Principal\)/)).toBeInTheDocument();
    expect(screen.getByText(copy("en", "common.deletion_policy"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /delete|remove/i })).toBeNull();
    expect(row.getByRole("link", { name: "Edit: Arroz selecto, Dec 3, 2026" })).toHaveAttribute("href", "/sales/21");
  });

  test("a date filters once its year is complete", async () => {
    const { calls } = api();
    await open("/sales");
    await screen.findByText("Dec 3, 2026");
    const asked = (): string[] => calls.filter((c) => c.path.startsWith("/api/sales/")).map((c) => queryOf(c.path)["date_from"] ?? "");
    setDate(control("common.date_from"), "0002-12-01");
    expect(control("common.date_from")).toHaveValue("0002-12-01");
    setDate(control("common.date_from"), "2026-12-01");
    await waitFor(() => {
      expect(asked()).toEqual(["", "2026-12-01"]);
    });
  });

  test("record: required fields, then the text as typed and the default location", async () => {
    const { calls } = api({ "POST /api/sales/": () => json(201, SALE) });
    const u = await open("/sales/new");
    await screen.findByLabelText(/^Date/);
    await u.click(button("common.save"));
    expect(screen.getByRole("alert")).toHaveTextContent("Fix 3 errors before saving");
    setDate(control("field.date"), "2026-12-03");
    await u.selectOptions(control("field.item"), String(FLOUR.id));
    await u.type(control("field.quantity"), "1.500");
    expect(screen.getByText("Reads as 1.5 kilograms.")).toBeInTheDocument();
    await u.click(button("common.save"));
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/sales/")?.body).toEqual({ date: "2026-12-03", item: 2, quantity: "1.500", unit_price: null, use_default_location: true });
  });

  test.each<[string, () => Response, "toast.save_failed" | "err.network_error"]>([
    ["a refusal", () => apiError(500, "server_error"), "toast.save_failed"],
    ["a gateway that gave up", () => apiError(504, "gateway_timeout"), "err.network_error"],
    ["a lost connection", () => { throw new TypeError("Failed to fetch"); }, "err.network_error"],
  ])("%s after the user left the form is still said (S2-08 review G2)", async (_name, outcome, message) => {
    let answer: () => void = () => undefined;
    api({
      "PATCH /api/sales/21/": async () => {
        await new Promise<void>((resolve) => { answer = resolve; });
        return outcome();
      },
    });
    const u = await open("/sales/21");
    await u.type(await screen.findByLabelText(/^Quantity/), "5");
    await u.click(button("common.save"));
    await u.click(screen.getByRole("link", { name: "Suppliers" }));
    await screen.findByText("Molinos del Cibao");
    answer();
    expect(await screen.findByText(copy("en", message))).toBeInTheDocument();
  });

  test.each<[Language, string]>([
    ["en", "Use only digits and one decimal point, for example 12.5. Do not use commas or spaces."],
    ["es", copy("es", "val.decimal_format")],
  ])("in %s a comma is refused, never read as something else", async (language, message) => {
    const { calls } = api();
    const u = await open("/sales/21", language);
    const quantity = await screen.findByLabelText(new RegExp(`^${copy(language, "field.quantity")}`));
    await u.clear(quantity);
    await u.type(quantity, "12,5");
    await u.click(button("common.save", language));
    expect(quantity).toHaveAccessibleDescription(expect.stringContaining(message) as string);
    expect(quantity).toHaveValue("12,5");
    expect(calls.some((c) => c.method === "PATCH")).toBe(false);
  });

  test("an item that left the offered list stays chosen on its own record", async () => {
    api({ "GET /api/items/": () => page([FLOUR]) });
    await open("/sales/21");
    expect(await screen.findByLabelText(/^Item/)).toHaveDisplayValue("ARR-001 \u00B7 Arroz selecto (Bag)");
  });
});

describe("purchases", () => {
  test("total is exact, a purchase without a received date is pending, status filters by it", async () => {
    const { calls } = api();
    const u = await open("/purchases");
    const row = await rowOf("Nov 20, 2026");
    expect(row.getByText("0.10")).toBeInTheDocument();
    expect(row.getByText("0.30")).toBeInTheDocument();
    expect(row.getByText("Pending")).toBeInTheDocument();
    await u.selectOptions(screen.getByRole("combobox", { name: "Status" }), "Received");
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toEqual({ ordering: "-ordered_date", received: "true" });
    });
  });

  test("offers the active parts of the item; a changed item keeps the part and says it does not match", async () => {
    const { calls } = api({
      "GET /api/supplier-parts/": (call) => page(queryOf(call.path)["item"] === "1" ? [PART] : []),
      "PATCH /api/purchases/31/": () => json(200, PURCHASE),
    });
    const u = await open("/purchases/31");
    const part = await screen.findByLabelText(/^Supplier part/);
    expect(part).toHaveDisplayValue("ARR-001 \u00B7 Molinos del Cibao \u00B7 10 bags per box");
    await u.selectOptions(control("field.item"), String(FLOUR.id));
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toMatchObject({ item: "2", is_active: "true" });
    });
    expect(part).toHaveValue("9");
    await u.click(button("common.save"));
    expect(part).toHaveAccessibleDescription(expect.stringContaining(copy("en", "val.part_mismatch")) as string);
    await u.selectOptions(part, "");
    await u.click(button("common.save"));
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ item: 2, supplier_part: null });
  });

  test("received before ordered is refused; receiving sends only the date", async () => {
    const { calls } = api({ "PATCH /api/purchases/31/": () => json(200, PURCHASE) });
    const u = await open("/purchases/31");
    const received = await screen.findByLabelText(/^Received date/);
    setDate(received, "2026-11-19");
    await u.click(button("common.save"));
    expect(received).toHaveAccessibleDescription(expect.stringContaining(copy("en", "val.received_before_ordered")) as string);
    setDate(received, "2026-11-20");
    await u.click(button("common.save"));
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.filter((c) => c.method === "PATCH").map((c) => c.body)).toEqual([{ received_date: "2026-11-20" }]);
  });
});

describe("stock", () => {
  test("overview: zero is a count, never counted says so, and the tier is not guessed", async () => {
    api();
    await open("/stock");
    const rice = await rowOf("ARR-001");
    expect(rice.getByText("0 bags")).toBeInTheDocument();
    const flour = await rowOf("HAR-010");
    expect(flour.getByText(copy("en", "stock.no_count"))).toBeInTheDocument();
    expect(flour.getByText(copy("en", "badge.not_evaluated"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /record|new/i })).toBeNull();
  });

  test("tabs: arrows, Home and End move the focus, Enter opens, and the focus stays on the tab", async () => {
    api();
    const u = await open("/stock");
    await screen.findByText("ARR-001");
    const tab = (name: string): HTMLElement => screen.getByRole("tab", { name });
    tab("Overview").focus();
    await u.keyboard("{ArrowLeft}");
    expect(tab("Stockouts")).toHaveFocus();
    await u.keyboard("{Home}{End}{ArrowRight}{ArrowRight}");
    expect(tab("Counts")).toHaveFocus();
    expect(tab("Overview")).toHaveAttribute("aria-selected", "true");
    await u.keyboard("{Enter}");
    expect(await screen.findByText("1 bag")).toBeInTheDocument();
    expect(tab("Counts")).toHaveFocus();
    expect(screen.getByRole("tabpanel", { name: "Counts" })).toBeInTheDocument();
  });

  test("each tab shows its records, signs and open ends in words", async () => {
    api({ "GET /api/stock-adjustments/": () => page([ADJUSTMENT, { ...ADJUSTMENT, id: 52, delta: "3.000", date: "2026-12-05" }]) });
    const u = await open("/stock?tab=adjustments");
    expect((await rowOf("Dec 2, 2026")).getByText("-2.5 bags")).toBeInTheDocument();
    expect((await rowOf("Dec 5, 2026")).getByText("+3 bags")).toBeInTheDocument();
    expect(screen.getAllByText("Damage")).toHaveLength(2);
    await u.click(screen.getByRole("tab", { name: "Stockouts" }));
    expect((await rowOf("Dec 4, 2026")).getByText("Ongoing")).toBeInTheDocument();
  });

  test.each<[string, string, Language]>([
    ["overview", "/api/stock-overview/", "en"],
    ["counts", "/api/stock-records/", "en"],
    ["adjustments", "/api/stock-adjustments/", "es"],
    ["stockouts", "/api/stockout-periods/", "es"],
  ])("the %s tab can be searched by item, and another tab starts without the search", async (tab, path, language) => {
    const { calls } = api();
    const u = await open(`/stock?tab=${tab}`, language);
    const box = await screen.findByRole("searchbox", { name: copy(language, "common.search") });
    expect(box).toHaveAttribute("placeholder", copy(language, "items.search_placeholder"));
    await u.type(box, "arroz");
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toMatchObject({ search: "arroz" });
    });
    expect(calls.at(-1)?.path).toContain(path);
    expect(await screen.findByRole("button", { name: copy(language, "common.clear_filters") })).toBeInTheDocument();
    await u.click(screen.getByRole("tab", { name: copy(language, tab === "counts" ? "stock.tab_stockouts" : "stock.tab_counts") }));
    expect(await screen.findByRole("searchbox")).toHaveValue("");
    expect(queryOf(calls.at(-1)?.path ?? "")).not.toHaveProperty("search");
  });

  test("a search without a match keeps the box, and is not the empty state", async () => {
    api({ "GET /api/stock-records/": () => page([]) });
    await open("/stock?tab=counts&q=zzz");
    expect(await screen.findByText(copy("en", "common.no_results"))).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveValue("zzz");
    expect(screen.queryByText(copy("en", "stock.empty_title"))).toBeNull();
  });

  test("a second count on the same date goes under the date, and saving returns to the tab", async () => {
    const taken = "A stock count for this item, location and date already exists.";
    const { calls } = api({ "POST /api/stock-records/": [() => invalid({ non_field_errors: [{ message: taken, code: "unique" }] }), () => json(201, COUNT)] });
    const u = await open("/stock?tab=counts");
    await u.click(await screen.findByRole("button", { name: "Record count" }));
    await u.selectOptions(await screen.findByLabelText(/^Item/), "1");
    setDate(control("field.as_of_date"), "2026-12-01");
    await u.type(control("field.on_hand"), "0");
    await u.click(button("common.save"));
    await waitFor(() => {
      expect(control("field.as_of_date")).toHaveAccessibleDescription(taken);
    });
    setDate(control("field.as_of_date"), "2026-12-02");
    await u.click(button("common.save"));
    expect(await screen.findByRole("tab", { name: "Counts" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
    expect(calls.filter((c) => c.method === "POST" && c.path === "/api/stock-records/").at(-1)?.body).toEqual({
      item: 1,
      as_of_date: "2026-12-02",
      on_hand: "0",
      source: "count",
      is_stockout: false,
      use_default_location: true,
    });
  });

  test("a count above 0 marked out of stock: the server's reason goes under the mark, and correcting the quantity clears it (S2-39)", async () => {
    const reason = "A count above 0 cannot be marked as out of stock.";
    api({ "POST /api/stock-records/": () => invalid({ is_stockout: [{ message: reason, code: "stockout_with_stock" }] }) });
    const u = await open("/stock/counts/new");
    await u.selectOptions(await screen.findByLabelText(/^Item/), "1");
    setDate(control("field.as_of_date"), "2026-12-01");
    await u.type(control("field.on_hand"), "5");
    await u.click(control("field.is_stockout"));
    await u.click(button("common.save"));
    await waitFor(() => {
      expect(control("field.is_stockout")).toHaveAccessibleDescription(expect.stringContaining(reason) as string);
    });
    await u.type(control("field.on_hand"), "{Backspace}0");
    expect(control("field.is_stockout")).not.toHaveAccessibleDescription(expect.stringContaining(reason) as string);
  });

  test("an adjustment needs a reason and cannot be zero", async () => {
    api();
    const u = await open("/stock/adjustments/new");
    await u.type(await screen.findByLabelText(/^Change in quantity/), "0");
    await u.click(button("common.save"));
    expect(control("field.delta")).toHaveAccessibleDescription(expect.stringContaining(copy("en", "val.delta_zero")) as string);
    expect(control("field.reason")).toHaveAccessibleDescription(copy("en", "val.reason_required"));
  });

  test("a stockout cannot end before it starts; an open end can be closed", async () => {
    const { calls } = api({ "PATCH /api/stockout-periods/61/": () => json(200, STOCKOUT) });
    const u = await open("/stock/stockouts/61");
    const end = await screen.findByLabelText(/^Stockout end/);
    setDate(end, "2026-12-03");
    await u.click(button("common.save"));
    expect(end).toHaveAccessibleDescription(expect.stringContaining(copy("en", "val.end_before_start")) as string);
    setDate(end, "2026-12-04");
    await u.click(button("common.save"));
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ end_date: "2026-12-04" });
  });
});

test.each(["/sales", "/purchases", "/stock?tab=counts", "/stock?tab=adjustments", "/stock?tab=stockouts"])("a viewer can only look at %s", async (route) => {
  api({}, "viewer");
  const u = await open(route);
  await u.click(await screen.findByRole("link", { name: /^View: Arroz selecto/ }));
  expect(await screen.findByLabelText(/^Item/)).toBeDisabled();
  expect(screen.queryByRole("button", { name: copy("en", "common.save") })).toBeNull();
});

test.each(["/supplier-parts/new", "/sales/new", "/purchases/new", "/stock/counts/new", "/stock/adjustments/new", "/stock/stockouts/new"])("a viewer opening %s by URL is refused, and nothing is loaded for it", async (route) => {
  const { calls } = api({}, "viewer");
  await open(route);
  expect(await screen.findByText(copy("en", "state.forbidden_title"))).toBeInTheDocument();
  expect(calls.some((c) => c.path.startsWith("/api/items/"))).toBe(false);
});
