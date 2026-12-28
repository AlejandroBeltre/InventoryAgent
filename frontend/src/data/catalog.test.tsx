import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";

import { startSession } from "../api/client";
import { setOnline } from "../api/connectivity";
import type { ItemRow, Role, Supplier, Unit } from "../api/types";
import type { Language } from "../i18n/language";
import { apiError, installFetch, json, tokenBody, user, userWithRole, type Handler } from "../test/fetchMock";
import { copy, renderApp } from "../test/render";
import { signedInRoutes } from "../test/setupApi";

afterEach(() => {
  vi.unstubAllGlobals();
});

const RICE: ItemRow = { id: 1, sku: "ARR-001", name: "Arroz selecto", category: null, category_name: null, stock_unit: "bag", net_content_quantity: "5.000", net_content_unit: "lb", net_content_label: "5 lb", min_stock: null, max_stock: null, is_active: true, forecast: null };
const SOAP: ItemRow = { id: 2, sku: "JAB-110", name: "Jabón de cuaba", category: null, category_name: null, stock_unit: "fl_oz", net_content_quantity: null, net_content_unit: null, net_content_label: null, min_stock: null, max_stock: null, is_active: false, forecast: null };
const MILL: Supplier = { id: 3, name: "Molinos del Cibao", is_active: true };
const unit = (code: string, kind: string): Unit => ({ code, kind, name: code, name_plural: code, abbreviation: code });
const UNITS = [unit("lb", "weight"), unit("l", "volume"), unit("dozen", "count"), unit("bag", "packaging")];

const page = (results: unknown[], count = results.length): Response => json(200, { count, next: null, previous: null, results });
const invalid = (errors: Record<string, { message: string; code: string }[]>): Response => apiError(400, "invalid_request", "The request is invalid.", { errors });

function api(routes: Record<string, Handler | Handler[]> = {}, role: Role = "admin"): ReturnType<typeof installFetch> {
  return installFetch({
    ...signedInRoutes(userWithRole(role)),
    "GET /api/items/": () => page([RICE, SOAP]),
    "GET /api/items/1/": () => json(200, RICE),
    "GET /api/suppliers/": () => page([MILL]),
    "GET /api/suppliers/3/": () => json(200, MILL),
    "GET /api/units/": () => json(200, { results: UNITS }),
    "GET /api/supplier-parts/": () => page([]),
    ...routes,
  });
}

const open = async (route: string, language: Language = "en"): Promise<ReturnType<typeof userEvent.setup>> => {
  await renderApp({ route, language });
  return userEvent.setup();
};
const field = (key: Parameters<typeof copy>[1], language: Language = "en"): HTMLElement => screen.getByRole("textbox", { name: new RegExp(`^${copy(language, key)}`) });
const select = (key: Parameters<typeof copy>[1]): HTMLElement => screen.getByRole("combobox", { name: new RegExp(`^${copy("en", key)}`) });
const save = (language: Language = "en"): HTMLElement => screen.getByRole("button", { name: copy(language, "common.save") });

describe("items list", () => {
  test.each<[Language, string, string, string]>([
    ["en", "Bag", "Fluid ounce", "Inactive"],
    ["es", "Bolsa", "Onza fluida", "Inactivo"],
  ])("in %s: units by name, net content with its unit, status as text", async (language, bag, ounce, inactive) => {
    api();
    await open("/items", language);
    const rice = (await screen.findByText("ARR-001")).closest("tr") as HTMLElement;
    expect(within(rice).getByText(bag)).toBeInTheDocument();
    expect(within(rice).getByText("5 lb")).toBeInTheDocument();
    expect(within(rice).getByText(copy(language, "badge.not_evaluated"))).toBeInTheDocument();
    const soap = screen.getByText("JAB-110").closest("tr") as HTMLElement;
    expect(within(soap).getByText(ounce)).toBeInTheDocument();
    expect(within(soap).getByText("\u2014")).toBeInTheDocument();
    expect(within(soap).getByText(inactive)).toBeInTheDocument();
  });

  test("the URL drives the request: filters, order and page", async () => {
    const { calls } = api({ "GET /api/items/": () => page([RICE], 30) });
    await open("/items?q=arroz&status=active&unit=bag&sort=-status&page=2&size=10");
    await screen.findByText("ARR-001");
    const query = new URLSearchParams(calls.find((c) => c.path.startsWith("/api/items/"))?.path.split("?")[1]);
    expect(Object.fromEntries(query)).toEqual({ search: "arroz", is_active: "true", stock_unit: "bag", ordering: "is_active", page: "2", page_size: "10" });
    expect(screen.getByText("Page 2 of 3")).toBeInTheDocument();
  });

  test("search waits for a pause, goes back to page 1, and Clear filters empties it and focuses it", async () => {
    const { calls } = api({ "GET /api/items/": () => page([RICE], 30) });
    const u = await open("/items?page=2");
    await screen.findByText("ARR-001");
    await u.type(screen.getByRole("searchbox"), "arr");
    await waitFor(() => {
      expect(calls.at(-1)?.path).toContain("search=arr");
    });
    expect(calls.at(-1)?.path).toContain("page=1&");
    expect(calls.filter((c) => c.path.includes("search="))).toHaveLength(1);
    await u.click(await screen.findByRole("button", { name: copy("en", "common.clear_filters") }));
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(screen.getByRole("searchbox")).toHaveFocus();
  });

  test("a sortable header toggles and says so", async () => {
    const { calls } = api();
    const u = await open("/items");
    await screen.findByText("ARR-001");
    const header = screen.getByRole("columnheader", { name: /^SKU/ });
    expect(header).toHaveAttribute("aria-sort", "ascending");
    await u.click(within(header).getByRole("button"));
    await waitFor(() => {
      expect(calls.at(-1)?.path).toContain("ordering=-sku");
    });
    expect(screen.getByRole("columnheader", { name: /^SKU/ })).toHaveAttribute("aria-sort", "descending");
  });

  test("a failed load is never an empty list, and Try again recovers", async () => {
    api({ "GET /api/items/": [() => apiError(500, "server_error"), () => page([RICE])] });
    const u = await open("/items");
    expect(await screen.findByText(copy("en", "state.load_failed_title"))).toBeInTheDocument();
    expect(screen.getByText("Error code: server_error")).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "items.empty_title"))).toBeNull();
    await u.click(screen.getByRole("button", { name: copy("en", "common.retry") }));
    expect(await screen.findByText("ARR-001")).toBeInTheDocument();
  });

  test("a page that no longer exists goes to page 1", async () => {
    api({ "GET /api/items/": (call) => (call.path.includes("page=9&") ? apiError(400, "invalid_page") : page([RICE])) });
    await open("/items?page=9");
    expect(await screen.findByText("ARR-001")).toBeInTheDocument();
  });

  test("no items at all and no match for the filters are different states", async () => {
    api({ "GET /api/items/": () => page([]) });
    const u = await open("/items");
    expect(await screen.findByText(copy("en", "items.empty_title"))).toBeInTheDocument();
    expect(screen.getByRole("link", { name: copy("en", "items.empty_cta_import") })).toHaveAttribute("href", "/import");
    await u.click(screen.getByRole("link", { name: "Suppliers" }));
    await screen.findByText("Molinos del Cibao");
  });

  test("filters without a match keep the toolbar", async () => {
    api({ "GET /api/items/": () => page([]) });
    await open("/items?q=zzz");
    expect(await screen.findByText(copy("en", "common.no_results"))).toBeInTheDocument();
    expect(screen.getByRole("searchbox")).toHaveValue("zzz");
  });

  test.each<Role>(["approver", "viewer"])("%s can look but has nothing to press", async (role) => {
    api({}, role);
    await open("/items");
    await screen.findByText("ARR-001");
    expect(screen.getByText(new RegExp(`Your role \\(${copy("en", `role.${role}`)}\\)`))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: copy("en", "items.new") })).toBeNull();
    expect(screen.queryByRole("button", { name: /activate/i })).toBeNull();
    expect(screen.getByRole("link", { name: "View: Arroz selecto" })).toBeInTheDocument();
  });

  test("offline: write buttons are unavailable", async () => {
    const { calls } = api();
    const u = await open("/items");
    await screen.findByText("ARR-001");
    act(() => {
      setOnline(false);
    });
    const reactivate = screen.getByRole("button", { name: "Reactivate: Jabón de cuaba" });
    expect(reactivate).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "New item" })).toHaveAttribute("aria-disabled", "true");
    await u.click(reactivate);
    expect(calls.some((c) => c.method === "PATCH")).toBe(false);
  });
});

describe("deactivate and reactivate", () => {
  test("deactivate asks first with focus on Cancel; a failure stays in the dialog", async () => {
    const { calls, count } = api({ "PATCH /api/items/1/": [() => apiError(500, "server_error"), () => json(200, { ...RICE, is_active: false })] });
    const u = await open("/items");
    await u.click(await screen.findByRole("button", { name: "Deactivate: Arroz selecto" }));
    const dialog = screen.getByRole("alertdialog", { name: "Deactivate Arroz selecto?" });
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(count("PATCH /api/items/1/")).toBe(0);
    await u.click(within(dialog).getByRole("button", { name: "Deactivate" }));
    expect(await within(dialog).findByText("Error code: server_error")).toBeInTheDocument();
    await u.click(within(dialog).getByRole("button", { name: "Deactivate" }));
    expect(await screen.findByText(copy("en", "toast.deactivated"))).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ is_active: false });
  });

  test("reactivate needs no confirmation; a failure is a banner", async () => {
    api({ "PATCH /api/items/2/": () => apiError(403, "permission_denied") });
    const u = await open("/items");
    await u.click(await screen.findByRole("button", { name: "Reactivate: Jabón de cuaba" }));
    expect(await screen.findByText(copy("en", "err.forbidden"))).toBeInTheDocument();
  });
});

describe("item form", () => {
  test("empty form: summary takes focus, nothing is sent; a change clears its message", async () => {
    const { calls } = api();
    const u = await open("/items/new");
    await screen.findByRole("button", { name: "Save" });
    await u.click(save());
    const summary = screen.getByRole("alert");
    expect(summary).toHaveFocus();
    expect(summary).toHaveTextContent("Fix 3 errors before saving");
    expect(field("field.sku")).toHaveAccessibleDescription(copy("en", "val.required"));
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/items/")).toBe(false);
    await u.type(field("field.sku"), "A");
    expect(field("field.sku")).not.toHaveAttribute("aria-invalid");
  });

  test("creates: decimals travel as text, then the list with a toast and focus on its heading", async () => {
    const { calls } = api({ "POST /api/items/": () => json(201, RICE) });
    const u = await open("/items/new");
    await screen.findByRole("button", { name: "Save" });
    await u.type(field("field.sku"), "ARR-001");
    await u.type(field("field.name"), "Arroz selecto");
    await u.selectOptions(select("field.stock_unit"), "bag");
    await u.type(field("field.net_content_quantity"), "1.250");
    await u.selectOptions(select("field.net_content_unit"), "lb");
    await u.click(save());
    expect(await screen.findByText(copy("en", "common.saved"))).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Items" })).toHaveFocus();
    });
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/items/")?.body).toEqual({ sku: "ARR-001", name: "Arroz selecto", stock_unit: "bag", net_content_quantity: "1.250", net_content_unit: "lb", is_active: true });
  });

  test("units are grouped, and net content offers only weight and volume", async () => {
    api();
    await open("/items/new");
    await screen.findByRole("button", { name: "Save" });
    const groups = (element: HTMLElement): (string | null)[] => within(element).getAllByRole("group").map((g) => g.getAttribute("label"));
    expect(groups(select("field.stock_unit"))).toEqual(["Weight", "Volume", "Count", "Packaging"]);
    expect(groups(select("field.net_content_unit"))).toEqual(["Weight", "Volume"]);
    expect(within(select("field.stock_unit")).getByRole("option", { name: "Pound (lb)" })).toBeInTheDocument();
  });

  test.each<Language>(["en", "es"])("in %s the server's messages show word for word, on the field and in the summary", async (language) => {
    const words = language === "en" ? "An item with this SKU already exists." : "Ya existe un artículo con este SKU.";
    const { calls } = api({ "PATCH /api/items/1/": () => invalid({ sku: [{ message: words, code: "unique" }] }) });
    const u = await open("/items/1", language);
    await screen.findByDisplayValue("ARR-001");
    await u.type(field("field.sku", language), "X");
    await u.click(save(language));
    await waitFor(() => {
      expect(field("field.sku", language)).toHaveAccessibleDescription(words);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(words);
    expect(calls.find((c) => c.method === "PATCH")?.headers.get("Accept-Language")).toBe(language);
    expect(field("field.sku", language)).toHaveValue("ARR-001X");
  });

  test("a problem with no field of its own is shown, not dropped", async () => {
    api({ "PATCH /api/items/1/": () => invalid({ non_field_errors: [{ message: "Something about the whole item.", code: "x" }] }) });
    const u = await open("/items/1");
    await screen.findByDisplayValue("ARR-001");
    await u.click(save());
    expect(await screen.findByText("Something about the whole item.")).toBeInTheDocument();
    expect(screen.getByText("Error code: invalid_request")).toBeInTheDocument();
  });

  test("an edit sends only what changed; 5.000 is edited as 5", async () => {
    const { calls } = api({ "PATCH /api/items/1/": () => json(200, RICE) });
    const u = await open("/items/1");
    expect(await screen.findByDisplayValue("5")).toBeInTheDocument();
    await u.type(field("field.name"), " 5 lb");
    await u.click(save());
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ name: "Arroz selecto 5 lb" });
  });

  test("a save cut off by a new sign-in says so and keeps the form (S2-08 review F6)", async () => {
    api({
      "PATCH /api/items/1/": () => {
        startSession({ ...tokenBody("new-session"), user: userWithRole("admin") });
        return apiError(401, "token_revoked");
      },
    });
    const u = await open("/items/1");
    await u.type(await screen.findByRole("textbox", { name: /^Name/ }), " x");
    await u.click(save());
    expect(await screen.findByText(/identity_changed/)).toBeInTheDocument();
    expect(field("field.name")).toHaveValue("Arroz selecto x");
  });

  test("a save that answers after the user moved on does not pull them back (S2-08 review F7)", async () => {
    let release: (response: Response) => void = () => undefined;
    api({ "PATCH /api/items/1/": () => new Promise<Response>((resolve) => { release = resolve; }) });
    const u = await open("/items/1");
    await u.type(await screen.findByRole("textbox", { name: /^Name/ }), " x");
    await u.click(save());
    await u.click(screen.getByRole("link", { name: "Suppliers" }));
    await screen.findByText("Molinos del Cibao");
    await act(async () => {
      release(json(200, RICE));
      await Promise.resolve();
    });
    expect(await screen.findByText(copy("en", "common.saved"))).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Suppliers" })).toBeInTheDocument();
  });

  test("a lost connection keeps the form and says nothing was reached", async () => {
    api({ "PATCH /api/items/1/": () => Promise.reject(new TypeError("Failed to fetch")) });
    const u = await open("/items/1");
    await screen.findByDisplayValue("ARR-001");
    await u.type(field("field.name"), "!");
    await u.click(save());
    expect(await screen.findByText("Error code: network_error")).toBeInTheDocument();
    expect(field("field.name")).toHaveValue("Arroz selecto!");
  });

  test("leaving with unsaved changes asks; without changes it does not; the list keeps its filters", async () => {
    const { calls } = api();
    const u = await open("/items?q=arr");
    await u.click(await screen.findByRole("link", { name: "Edit: Arroz selecto" }));
    await screen.findByDisplayValue("ARR-001");
    await u.type(field("field.name"), "!");
    await u.click(screen.getByRole("button", { name: "Back" }));
    const dialog = screen.getByRole("alertdialog", { name: copy("en", "dialog.unsaved_title") });
    expect(within(dialog).getByRole("button", { name: "Keep editing" })).toHaveFocus();
    await u.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    expect(field("field.name")).toHaveValue("Arroz selecto!");
    await u.type(field("field.name"), "{Backspace}");
    await u.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByRole("searchbox")).toHaveValue("arr");
    expect(calls.filter((c) => c.path.startsWith("/api/items/?")).at(-1)?.path).toContain("search=arr");
  });

  test("session expired during a save: sign in again in place, the typed text is still there", async () => {
    const me = user();
    let refreshes = 0;
    api({
      "POST /api/auth/token/refresh/": () => ((refreshes += 1) === 1 ? json(200, tokenBody("t1", me)) : apiError(401, "token_revoked")),
      "POST /api/auth/login/": () => json(200, tokenBody("t2", me)),
      "PATCH /api/items/1/": [() => apiError(401, "token_expired"), () => json(200, RICE)],
    });
    const u = await open("/items/1");
    await screen.findByDisplayValue("ARR-001");
    await u.type(field("field.name"), "!");
    await u.click(save());
    const dialog = await screen.findByRole("alertdialog");
    await u.type(within(dialog).getByLabelText(/^Password/), "pw");
    await u.click(within(dialog).getByRole("button", { name: copy("en", "state.session_expired_cta") }));
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(field("field.name")).toHaveValue("Arroz selecto!");
    await u.click(save());
    expect(await screen.findByText(copy("en", "common.saved"))).toBeInTheDocument();
  });

  test("a viewer sees the fields disabled and no Save; /items/new is forbidden", async () => {
    api({}, "viewer");
    await open("/items/1");
    expect(await screen.findByDisplayValue("ARR-001")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  test("a viewer opening /items/new gets Forbidden", async () => {
    api({}, "viewer");
    await open("/items/new");
    expect(await screen.findByText("Error code: forbidden")).toBeInTheDocument();
  });

  test.each(["/items/abc", "/items/0", "/items/99"])("%s is not found", async (route) => {
    api({ "GET /api/items/99/": () => apiError(404, "not_found") });
    await open(route);
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "state.not_found_title") })).toBeInTheDocument();
  });
});

describe("suppliers", () => {
  test("list in Spanish, then create one", async () => {
    const { calls } = api({ "POST /api/suppliers/": () => json(201, MILL) });
    const u = await open("/suppliers", "es");
    expect(await screen.findByText("Molinos del Cibao")).toBeInTheDocument();
    await u.click(screen.getByRole("button", { name: "Nuevo proveedor" }));
    await u.type(field("field.name", "es"), "Lácteos del Yaque");
    await u.click(save("es"));
    expect(await screen.findByText("Guardado.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST" && c.path === "/api/suppliers/")?.body).toEqual({ name: "Lácteos del Yaque", is_active: true });
  });

  test("edit sends only the change; a name over 200 characters is refused before sending", async () => {
    const { calls } = api({ "PATCH /api/suppliers/3/": () => json(200, MILL) });
    const u = await open("/suppliers/3");
    await screen.findByDisplayValue("Molinos del Cibao");
    await u.clear(field("field.name"));
    await u.click(field("field.name"));
    await u.paste("x".repeat(201));
    await u.click(save());
    expect(field("field.name")).toHaveAccessibleDescription("Use 200 characters or fewer.");
    await u.type(field("field.name"), "{Backspace}");
    await u.click(screen.getByRole("checkbox"));
    await u.click(save());
    await screen.findByText(copy("en", "common.saved"));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ name: "x".repeat(200), is_active: false });
  });
});
