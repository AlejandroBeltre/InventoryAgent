import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { Role } from "../api/types";
import type { Language } from "../i18n/language";
import { apiError, json } from "../test/fetchMock";
import { copy } from "../test/render";
import { api, button, control, invalid, MILL, open, page, PART, PORT, queryOf, RICE } from "./dataTestKit";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("supplier parts list", () => {
  test.each<[Language, string, string]>([
    ["en", "20 bags", "10 bags per box"],
    ["es", "20 bolsas", "10 bolsas por caja"],
  ])("in %s: quantities and packs in words", async (language, moq, pack) => {
    api();
    await open("/supplier-parts", language);
    const row = (await screen.findByText("ARR-001")).closest("tr") as HTMLElement;
    expect(within(row).getByText(MILL.name)).toBeInTheDocument();
    expect(within(row).getByText(moq)).toBeInTheDocument();
    expect(within(row).getByText(pack)).toBeInTheDocument();
    expect(within(row).getByText("152.50")).toBeInTheDocument();
  });

  test("the URL drives the request, and the supplier filter lists every supplier", async () => {
    const { calls } = api();
    const u = await open("/supplier-parts?status=inactive&sort=-moq");
    await screen.findByText("ARR-001");
    const asked = (): Record<string, string> => queryOf(calls.filter((c) => c.path.startsWith("/api/supplier-parts/")).at(-1)?.path ?? "");
    expect(asked()).toEqual({ is_active: "false", ordering: "-moq" });
    await u.selectOptions(await screen.findByRole("combobox", { name: "Supplier" }), PORT.name);
    await waitFor(() => {
      expect(asked()).toEqual({ is_active: "false", ordering: "-moq", supplier: "4" });
    });
  });

  test("a refused reactivation says why, in the server's words", async () => {
    const why = "This item is inactive: its supplier parts cannot be reactivated.";
    api({
      "GET /api/supplier-parts/": () => page([{ ...PART, is_active: false }]),
      "PATCH /api/supplier-parts/9/": () => invalid({ is_active: [{ message: why, code: "item_inactive" }] }),
    });
    const u = await open("/supplier-parts");
    await u.click(await screen.findByRole("button", { name: `Reactivate: ${MILL.name} / ${RICE.name}` }));
    expect(await screen.findByText(why)).toBeInTheDocument();
  });

  test.each<Role>(["approver", "viewer"])("%s opens a part read-only, without asking for choices", async (role) => {
    const { calls } = api({}, role);
    await open("/supplier-parts/9");
    expect(await screen.findByLabelText(/^Minimum order quantity/)).toBeDisabled();
    expect(control("field.item")).toHaveDisplayValue("ARR-001 \u00B7 Arroz selecto (Bag)");
    expect(screen.queryByRole("button", { name: copy("en", "common.save") })).toBeNull();
    expect(calls.some((c) => c.path.startsWith("/api/suppliers/"))).toBe(false);
  });
});

test("a supplier in the URL is sent as it is, not read as another number (S2-08 review G4)", async () => {
  const { calls } = api();
  await open("/supplier-parts?supplier=1e1");
  await screen.findByText("ARR-001");
  expect(queryOf(calls.find((c) => c.path.startsWith("/api/supplier-parts/"))?.path ?? "")["supplier"]).toBe("1e1");
});

describe("supplier part form", () => {
  test("offers only active items and suppliers, reads the pack back, and sends decimals as typed", async () => {
    const { calls } = api({ "POST /api/supplier-parts/": () => json(201, PART) });
    const u = await open("/supplier-parts/new");
    await screen.findByLabelText(/^Supplier/);
    for (const list of ["/api/items/", "/api/suppliers/"]) {
      expect(queryOf(calls.find((c) => c.path.startsWith(list))?.path ?? "")).toMatchObject({ is_active: "true" });
    }
    expect(screen.getByText(copy("en", "pack.preview_empty"))).toBeInTheDocument();
    await u.selectOptions(control("field.supplier"), MILL.name);
    await u.selectOptions(control("field.item"), "1");
    await u.selectOptions(control("field.pack_unit"), "box");
    expect(screen.getByText("1 bag per box")).toBeInTheDocument();
    await u.clear(control("field.units_per_pack"));
    await u.type(control("field.units_per_pack"), "12.50");
    expect(screen.getByText("12.5 bags per box")).toBeInTheDocument();
    expect(screen.getByText("Reads as 1 bag.")).toBeInTheDocument();
    await u.type(control("field.lead_time"), "7");
    await u.type(control("field.unit_cost"), "0.1234");
    await u.click(button("common.save"));
    expect(await screen.findByText(copy("en", "common.saved"))).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/supplier-parts/")?.body).toEqual({
      supplier: 3,
      item: 1,
      moq: "1",
      pack_size: "12.50",
      pack_unit: "box",
      lead_time_days: 7,
      unit_cost: "0.1234",
      is_active: true,
    });
  });

  test("the pair cannot change once saved, and only the edit travels", async () => {
    const { calls } = api({ "PATCH /api/supplier-parts/9/": () => json(200, PART) });
    const u = await open("/supplier-parts/9");
    const cost = await screen.findByLabelText(/^Unit cost/);
    expect(cost).toHaveValue("152.5");
    expect(control("field.supplier")).toBeDisabled();
    expect(control("field.item")).toBeDisabled();
    await u.clear(cost);
    await u.type(cost, "160");
    await u.click(button("common.save"));
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ unit_cost: "160" });
  });

  test("a duplicate pair goes under the item", async () => {
    const taken = "This supplier already has a part for this item.";
    api({ "POST /api/supplier-parts/": () => invalid({ non_field_errors: [{ message: taken, code: "unique" }] }) });
    const u = await open("/supplier-parts/new");
    await u.selectOptions(await screen.findByLabelText(/^Supplier/), "3");
    await u.selectOptions(control("field.item"), "1");
    await u.selectOptions(control("field.pack_unit"), "box");
    await u.type(control("field.lead_time"), "7");
    await u.type(control("field.unit_cost"), "1");
    await u.click(button("common.save"));
    await waitFor(() => {
      expect(control("field.item")).toHaveAccessibleDescription(taken);
    });
    expect(screen.getByRole("alert")).toHaveFocus();
  });
});

describe("parts of an item", () => {
  test("add in a dialog: the item is given, saving reloads the table and gives the focus back", async () => {
    const { calls } = api({ "GET /api/supplier-parts/": [() => page([]), () => page([PART])], "POST /api/supplier-parts/": () => json(201, PART) });
    const u = await open("/items/1");
    expect(await screen.findByText(copy("en", "items.parts_empty"))).toBeInTheDocument();
    await u.click(button("parts.add"));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByLabelText(/^Item/)).toBeDisabled();
    expect(dialog.getByLabelText(/^Item/)).toHaveValue("1");
    await u.selectOptions(dialog.getByLabelText(/^Supplier/), "3");
    await u.selectOptions(dialog.getByLabelText(/^Pack unit/), "box");
    await u.type(dialog.getByLabelText(/^Lead time/), "7");
    await u.type(dialog.getByLabelText(/^Unit cost/), "152.5");
    await u.click(dialog.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("10 bags per box")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(button("parts.add")).toHaveFocus();
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/supplier-parts/")?.body).toMatchObject({ item: 1, supplier: 3 });
    expect(calls.some((c) => c.method === "PATCH")).toBe(false); // the item form around it was not sent
  });

  test("closing a changed dialog asks first, and Keep editing keeps the text", async () => {
    api();
    const u = await open("/items/1");
    await u.click(await screen.findByRole("button", { name: `Edit: ${MILL.name} / ${RICE.name}` }));
    const cost = within(screen.getByRole("dialog")).getByLabelText(/^Unit cost/);
    await u.type(cost, "9");
    await u.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: copy("en", "dialog.keep_editing") }));
    expect(cost).toHaveValue("152.59");
    await u.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: copy("en", "dialog.discard") }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("heading", { level: 1, name: copy("en", "items.edit_title") })).toBeInTheDocument();
  });

  test("a save that answers after its dialog was closed leaves the next dialog alone (S2-08 review G1)", async () => {
    let answer: (response: Response) => void = () => undefined;
    api({
      "GET /api/supplier-parts/": [() => page([PART]), () => apiError(500, "server_error")],
      "PATCH /api/supplier-parts/9/": () => new Promise<Response>((resolve) => { answer = resolve; }),
    });
    const u = await open("/items/1");
    await u.click(await screen.findByRole("button", { name: /^Edit: / }));
    await u.type(screen.getByRole("dialog").querySelector("#part-unit_cost") as HTMLElement, "1");
    await u.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    await u.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await u.click(button("dialog.discard"));
    await u.click(button("parts.add"));
    await u.type(within(screen.getByRole("dialog")).getByLabelText(/^Unit cost/), "77");
    answer(json(200, PART));
    // The table then fails to reload, which must not take the form away either.
    expect(await screen.findByText(copy("en", "state.load_failed_title"))).toBeInTheDocument();
    expect(screen.getByText(copy("en", "common.saved"))).toBeInTheDocument();
    expect(within(screen.getByRole("dialog")).getByLabelText(/^Unit cost/)).toHaveValue("77");
  });

  test("deactivate asks first", async () => {
    const { calls } = api({ "PATCH /api/supplier-parts/9/": () => json(200, { ...PART, is_active: false }) });
    const u = await open("/items/1");
    await u.click(await screen.findByRole("button", { name: `Deactivate: ${MILL.name} / ${RICE.name}` }));
    const question = within(screen.getByRole("alertdialog", { name: copy("en", "parts.deactivate_title") }));
    await u.click(question.getByRole("button", { name: "Deactivate" }));
    expect(await screen.findByText(copy("en", "toast.deactivated"))).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ is_active: false });
  });

  test("a failed load is not an empty list; the item form stays usable", async () => {
    api({ "GET /api/supplier-parts/": () => apiError(500, "server_error") });
    await open("/items/1");
    expect(await screen.findByText(copy("en", "state.load_failed_title"))).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "items.parts_empty"))).toBeNull();
    expect(button("common.save")).toBeInTheDocument();
  });

  test("a viewer sees the parts and nothing to press", async () => {
    api({}, "viewer");
    await open("/items/1");
    expect(await screen.findByText("10 bags per box")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /supplier part|activate|^Edit/i })).toBeNull();
  });
});

test("a supplier lists what it sells, with links to the items", async () => {
  const { calls } = api();
  await open("/suppliers/3");
  expect(await screen.findByRole("link", { name: "ARR-001 Arroz selecto" })).toHaveAttribute("href", "/items/1");
  expect(queryOf(calls.find((c) => c.path.startsWith("/api/supplier-parts/"))?.path ?? "")).toEqual({ supplier: "3", ordering: "item_sku" });
});
