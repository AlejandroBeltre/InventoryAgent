import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import type { ImportJobDetail, ImportOptions, ImportRowError } from "../api/types";
import type { Language } from "../i18n/language";
import { apiError, installFetch, installUploads, json, tokenBody, user, userWithRole, type Handler } from "../test/fetchMock";
import { copy, renderApp, type Key } from "../test/render";
import { signedInRoutes } from "../test/setupApi";

const column = (key: string, label: string): ImportOptions["templates"][number]["columns"][number] => ({ key, label, required: true, hint: "" });
const OPTIONS: ImportOptions = {
  max_file_bytes: 2 * 1024 * 1024,
  max_rows: 50_000,
  templates: [
    {
      entity: "supplier_parts",
      columns: [column("supplier", "Supplier"), column("moq", "Minimum order"), column("pack_unit", "Pack unit"), column("unit_cost", "Unit cost"), column("is_active", "Active")],
    },
    { entity: "items", columns: [column("sku", "SKU")] },
  ],
};

const JOB: ImportJobDetail = {
  id: 12,
  entity: "supplier_parts",
  file_name: "partes.csv",
  file_format: "csv",
  file_size: 2048,
  status: "check_queued",
  total_rows: null,
  rows_checked: 0,
  blank_rows: 0,
  valid_rows: null,
  invalid_rows: null,
  imported_rows: 0,
  error: null,
  warnings: [],
  can_commit: false,
  is_stalled: false,
  created_at: "2026-12-26T15:00:00Z",
  checked_at: null,
  commit_requested_at: null,
  finished_at: null,
  details_removed_at: null,
  preview: [],
};
const CHECKING: ImportJobDetail = { ...JOB, status: "checking", total_rows: 48_000, rows_checked: 12_000 };
const READY: ImportJobDetail = {
  ...JOB,
  status: "ready",
  total_rows: 48_000,
  rows_checked: 48_000,
  valid_rows: 47_998,
  invalid_rows: 2,
  can_commit: true,
  checked_at: "2026-12-26T15:01:00Z",
  preview: [{ row: 2, values: { supplier: "Molinos del Cibao", moq: "12.500", pack_unit: "box", unit_cost: "285.0000", is_active: false } }],
};
const PARTIAL: ImportJobDetail = { ...READY, status: "completed_with_rejections", imported_rows: 47_998, can_commit: false };
const failed = (code: string, extra: Partial<ImportJobDetail> = {}): ImportJobDetail => ({
  ...READY,
  status: "failed",
  can_commit: false,
  error: { code, message: `server text for ${code}`, params: {}, reference: "" },
  ...extra,
});
const rowError = (id: number, code: string, value: string, params: Record<string, unknown> = {}): ImportRowError => ({
  id,
  job: 12,
  row: id + 5,
  column: "moq",
  column_label: "Minimum order",
  value,
  code,
  params,
  message: `server text for ${code}`,
});

const page = (results: unknown[], count = results.length): Response => json(200, { count, next: null, previous: null, results });
const always = (job: ImportJobDetail): Handler => () => json(200, job);

function api(routes: Record<string, Handler | Handler[]> = {}): ReturnType<typeof installFetch> {
  installUploads();
  return installFetch({
    ...signedInRoutes(userWithRole("buyer")),
    "GET /api/imports/options/": () => json(200, OPTIONS),
    "GET /api/import-errors/": () => page([rowError(1, "decimal_format", "12,5"), rowError(2, "invalid_unit", " cajon")]),
    ...routes,
  });
}

async function open(route = "/import", language: Language = "en"): Promise<ReturnType<typeof userEvent.setup>> {
  await renderApp({ route, language });
  await screen.findByRole("heading", { level: 1 });
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}
const button = (key: Key, language: Language = "en"): HTMLElement => screen.getByRole("button", { name: copy(language, key) });
const currentStep = (): string => document.querySelector("[aria-current='step']")?.textContent ?? "";
const csv = (name = "partes.csv", content = "a,b\n1,2\n"): File => new File([content], name);
const choose = async (file: File): Promise<void> => {
  fireEvent.change(await screen.findByTestId("file"), { target: { files: [file] } });
};
const tick = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("language", () => {
  test.each<[Language, Language]>([
    ["es", "en"],
    ["en", "es"],
  ])("from %s to %s on an open import: the server's texts follow without a reload (S2-40)", async (from, to) => {
    const texts = {
      en: { column: "Pack unit", reason: "Not an allowed unit.", warning: "Imported before." },
      es: { column: "Unidad de empaque", reason: "Unidad no permitida.", warning: "Ya importado." },
    };
    // Answers in the language of the request, like the API.
    const words = (call: Parameters<Handler>[0]): (typeof texts)["en"] => texts[call.headers.get("Accept-Language") as Language];
    api({
      "GET /api/imports/options/": (call) => json(200, { ...OPTIONS, templates: [{ entity: "supplier_parts", columns: [column("pack_unit", words(call).column)] }] }),
      "GET /api/imports/12/": (call) => json(200, { ...READY, warnings: [{ code: "same_file_imported", params: {}, message: words(call).warning }] }),
      "GET /api/import-errors/": (call) => page([{ ...rowError(2, "invalid_unit", " cajon"), column_label: words(call).column, message: words(call).reason }]),
    });
    const u = await open("/import?job=12", from);
    expect(await screen.findByText(texts[from].reason)).toBeInTheDocument();
    expect(await screen.findByRole("columnheader", { name: texts[from].column })).toBeInTheDocument();
    await u.click(screen.getByRole("button", { name: copy(to, `lang.${to}`) }));
    expect(await screen.findByText(texts[to].reason)).toBeInTheDocument();
    expect(await screen.findByRole("columnheader", { name: texts[to].column })).toBeInTheDocument();
    expect(await screen.findByText(texts[to].warning)).toBeInTheDocument();
    for (const old of Object.values(texts[from])) {
      expect(screen.queryByText(old)).not.toBeInTheDocument();
    }
  });
});

describe("the whole way", () => {
  test("choose, upload, check, review, import: nothing is imported before the button", async () => {
    const { calls, count } = api({
      "POST /api/imports/": () => json(201, JOB),
      "GET /api/imports/12/": [always(JOB), always(CHECKING), always(READY), always({ ...READY, status: "running" }), always(PARTIAL)],
      "POST /api/imports/12/commit/": () => json(202, { ...READY, status: "queued", can_commit: false }),
    });
    const u = await open();
    await u.click(await screen.findByRole("radio", { name: "Supplier parts" }));
    expect(screen.getByText(/Quantities take up to 3 decimals/)).toBeInTheDocument();
    await u.click(button("common.next"));
    expect(screen.getByRole("heading", { level: 2, name: /^Upload your file/ })).toHaveFocus();
    expect(screen.getByText("Accepted: .csv and .xlsx. Up to 2 MB and 50,000 rows.")).toBeInTheDocument();

    const file = csv("partes ñ.csv");
    await choose(file);
    expect(await screen.findByText("Queued", { selector: ".muted" })).toBeInTheDocument();
    const sent = calls.find((c) => c.method === "POST" && c.path === "/api/imports/?entity=supplier_parts");
    expect(sent?.file).toBe(file);
    expect(sent?.headers.get("X-File-Name")).toBe("partes%20%C3%B1.csv");
    expect(sent?.headers.get("Content-Type")).toBe("application/octet-stream");
    expect(sent?.headers.get("Authorization")).toBe("Bearer boot-access");

    await tick(1000);
    expect(await screen.findByText("Checking rows… 12,000 of 48,000")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
    expect(screen.getByText(copy("en", "import.large_file_note"))).toBeInTheDocument();

    await tick(1000);
    const heading = await screen.findByRole("heading", { level: 2, name: /^Review before importing/ });
    expect(heading).toHaveFocus();
    expect(currentStep()).toContain("Review");
    expect(screen.getByText(copy("en", "import.no_correction"))).toBeInTheDocument();
    await tick(20_000);
    expect(count("POST /api/imports/12/commit/")).toBe(0);

    await u.click(screen.getByRole("button", { name: "Import 47,998 valid rows" }));
    expect(await screen.findByText(copy("en", "import.leave_note"))).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
    await tick(1000);
    expect(await screen.findByText(copy("en", "import.result_partial"), { selector: "h3" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Supplier parts" })).toHaveAttribute("href", "/supplier-parts");
    const asked = count("GET /api/imports/12/");
    await tick(30_000);
    expect(count("GET /api/imports/12/")).toBe(asked);
    expect(count("POST /api/imports/12/commit/")).toBe(1);
  });
});

describe("templates", () => {
  test("in the UI language unless another is chosen, saved under a name that says what it is", async () => {
    const saved: string[] = [];
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      saved.push(this.download);
    });
    const { calls } = api({ "GET /api/imports/templates/items/": [() => new Response("sku\n"), () => new Response("sku\n"), () => apiError(500, "server_error")] });
    const u = await open("/import", "es");
    await u.click(await screen.findByRole("button", { name: copy("es", "import.template_csv") }));
    await waitFor(() => { expect(saved).toEqual(["items-es.csv"]); });
    await u.selectOptions(screen.getByLabelText(copy("es", "import.template_language")), "en");
    await u.click(button("import.template_xlsx", "es"));
    await waitFor(() => { expect(saved).toEqual(["items-es.csv", "items-en.xlsx"]); });
    expect(calls.filter((c) => c.path.includes("templates")).map((c) => c.path.split("?")[1])).toEqual(["type=csv&language=es", "type=xlsx&language=en"]);
    await u.click(button("import.template_csv", "es"));
    expect(await screen.findByRole("alert")).toHaveTextContent("server_error");
    expect(saved).toHaveLength(2);
  });
});

describe("upload", () => {
  const toUpload = async (language: Language = "en"): Promise<ReturnType<typeof userEvent.setup>> => {
    const u = await open("/import", language);
    await u.click(await screen.findByRole("button", { name: copy(language, "common.next") }));
    return u;
  };

  test.each<[string, File, string, string]>([
    ["another type", csv("datos.pdf"), "wrong_type", "Only .csv and .xlsx files are accepted."],
    ["too large", csv("a.csv", "x".repeat(2 * 1024 * 1024 + 1)), "file_too_large", "The file is larger than 2 MB."],
    ["empty", csv("a.csv", ""), "empty_file", "The file has no data rows."],
  ])("%s is refused before it is sent, with its code", async (_name, file, code, text) => {
    const { calls } = api();
    await toUpload();
    await choose(file);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(text);
    expect(alert).toHaveTextContent(`Error code: ${code}`);
    expect(alert).toHaveTextContent(file.name);
    expect(calls.some((c) => c.method === "POST" && c.path.startsWith("/api/imports/"))).toBe(false);
  });

  test.each<[string, Handler, string, string]>([
    ["a lost connection", () => { throw new TypeError("Failed to fetch"); }, "upload_failed", copy("en", "import.err.upload_failed")],
    ["a gateway's 413", () => new Response("<html>", { status: 413 }), "file_too_large", "larger than 2 MB"],
    ["too many open imports", () => apiError(409, "too_many_open_imports", "Finish or cancel one."), "too_many_open_imports", "Finish or cancel one."],
    ["no queue", () => apiError(503, "queue_unavailable", "No rows were imported."), "queue_unavailable", "No rows were imported."],
  ])("%s is said with its code, and another file can be chosen", async (_name, answer, code, text) => {
    api({ "POST /api/imports/": answer });
    await toUpload();
    await choose(csv());
    const alert = await screen.findByText(new RegExp(`Error code: ${code}`));
    expect(alert.closest("[role=alert]")).toHaveTextContent(text);
    expect(button("import.choose_file")).toBeEnabled();
  });

  test("progress is shown, and Cancel stops the upload", async () => {
    const { count } = api({ "POST /api/imports/": () => new Promise<Response>(() => undefined) });
    const u = await toUpload();
    fireEvent.drop(screen.getByTestId("drop"), { dataTransfer: { files: [csv()] } });
    expect(await screen.findByText("Uploading partes.csv… 50%")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");
    await u.click(button("import.cancel_check"));
    expect(await screen.findByTestId("file")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(count("GET /api/imports/12/")).toBe(0);
  });

  test("a refused token is refreshed and the file is sent once more", async () => {
    const me = user();
    const { calls } = api({
      "POST /api/auth/token/refresh/": [() => json(200, tokenBody("first", me)), () => json(200, tokenBody("second", me))],
      "POST /api/imports/": [() => apiError(401, "token_expired"), () => json(201, JOB)],
      "GET /api/imports/12/": always(READY),
    });
    await toUpload();
    await choose(csv());
    await screen.findByRole("heading", { level: 2, name: /^Review before importing/ });
    const uploads = calls.filter((c) => c.method === "POST" && c.path.startsWith("/api/imports/"));
    expect(uploads.map((c) => c.headers.get("Authorization"))).toEqual(["Bearer first", "Bearer second"]);
    expect(uploads[1]?.file).toBe(uploads[0]?.file);
  });

  test("a file refused by the check says why, and the next file starts over", async () => {
    const next = { ...READY, id: 13 };
    api({
      "POST /api/imports/": () => json(201, next),
      "GET /api/imports/12/": always(failed("missing_columns", { checked_at: null, preview: [], error: { code: "missing_columns", message: "Required columns are missing: Pack unit.", params: { columns: ["pack_unit"] }, reference: "" } })),
      "GET /api/imports/13/": always(next),
    });
    await open("/import?job=12");
    const alert = await screen.findByText("Required columns are missing: Pack unit.");
    expect(alert.closest("[role=alert]")).toHaveTextContent("Error code: missing_columns");
    expect(currentStep()).toContain("Upload file");
    await choose(csv());
    expect(await screen.findByRole("heading", { level: 2, name: /^Review before importing/ })).toBeInTheDocument();
  });
});

describe("review", () => {
  test("costs in the preview name the organisation's currency (S2-34)", async () => {
    const me = user({ tenant: { id: 1, name: "Distribuidora Costa Norte", slug: "costa-norte", currency_code: "DOP" } });
    api({ ...signedInRoutes(me), "GET /api/imports/12/": always(READY) });
    await open("/import?job=12");
    const cost = (await screen.findByText("DOP")).closest("td");
    expect(cost).toHaveTextContent("$285.00 DOP");
  });

  test.each<[Language, string]>([
    ["en", "Import 47,998 valid rows"],
    ["es", "Importar 47,998 filas válidas"],
  ])("in %s: counts, each rejected row with its reason, and the valid rows as they will be stored", async (language, commitLabel) => {
    const { calls } = api({ "GET /api/imports/12/": always({ ...READY, blank_rows: 1, warnings: [{ code: "same_file_imported", message: "Already imported.", params: {} }] }) });
    const u = await open("/import?job=12", language);
    expect(await screen.findByRole("button", { name: commitLabel })).toBeInTheDocument();
    const errors = within(await screen.findByRole("region", { name: copy(language, "import.errors_title") }));
    const comma = within(errors.getByText("12,5").closest("tr") as HTMLElement);
    expect(comma.getByText(copy(language, "import.row.decimal_format"))).toBeInTheDocument();
    expect(comma.getByText("6")).toBeInTheDocument();
    expect(errors.getByText("server text for invalid_unit")).toBeInTheDocument();
    expect(screen.getByText("Already imported.")).toBeInTheDocument();
    expect(screen.getByText(language === "en" ? "1 blank row was skipped" : "Se omitió 1 fila en blanco")).toBeInTheDocument();
    const preview = within(screen.getByRole("region", { name: language === "en" ? "Valid rows (first 1)" : "Filas válidas (primeras 1)" }));
    for (const text of ["Molinos del Cibao", "12.5", language === "en" ? "Box" : "Caja", "285.00", copy(language, "common.inactive")]) {
      expect(preview.getByText(text)).toBeInTheDocument();
    }
    await u.click(errors.getByRole("button", { name: new RegExp(copy(language, "import.col_column")) }));
    await waitFor(() => {
      expect(calls.at(-1)?.path).toBe("/api/import-errors/?job=12&ordering=column&page=1&page_size=10");
    });
  });

  test("no valid rows: nothing to import, and the button does nothing", async () => {
    const { count } = api({ "GET /api/imports/12/": always({ ...READY, valid_rows: 0, invalid_rows: 2, can_commit: false, preview: [] }) });
    const u = await open("/import?job=12");
    expect(await screen.findByText(copy("en", "import.no_valid"))).toBeInTheDocument();
    const commit = screen.getByRole("button", { name: "Import 0 valid rows" });
    expect(commit).toHaveAttribute("aria-disabled", "true");
    await u.click(commit);
    expect(count("POST /api/imports/12/commit/")).toBe(0);
  });

  test("another file drops this one first", async () => {
    const { count } = api({ "GET /api/imports/12/": always(READY), "POST /api/imports/12/cancel/": () => json(200, { ...READY, status: "cancelled" }) });
    const u = await open("/import?job=12");
    await u.click(await screen.findByRole("button", { name: copy("en", "import.choose_other") }));
    expect(await screen.findByRole("heading", { level: 2, name: "Upload your file · Supplier parts" })).toHaveFocus();
    expect(count("POST /api/imports/12/cancel/")).toBe(1);
  });

  test("a commit whose answer was lost is asked about, not repeated", async () => {
    const { count } = api({
      "GET /api/imports/12/": [always(READY), always(PARTIAL)],
      "POST /api/imports/12/commit/": () => { throw new TypeError("Failed to fetch"); },
    });
    const u = await open("/import?job=12");
    await u.click(await screen.findByRole("button", { name: /^Import 47,998/ }));
    expect(await screen.findByText(copy("en", "import.result_partial"), { selector: "h3" })).toBeInTheDocument();
    expect(count("POST /api/imports/12/commit/")).toBe(1);
  });

  test("a refused commit says so and keeps the review", async () => {
    api({ "GET /api/imports/12/": always(READY), "POST /api/imports/12/commit/": () => apiError(409, "import_not_ready", "Not now.") });
    const u = await open("/import?job=12");
    await u.click(await screen.findByRole("button", { name: /^Import 47,998/ }));
    expect((await screen.findByText("Not now.")).closest("[role=alert]")).toHaveTextContent("Error code: import_not_ready");
    expect(currentStep()).toContain("Review");
  });
});

describe("result", () => {
  test("a crash: no rows were imported, code and reference, and Try again", async () => {
    const crash = failed("job_failed", { can_commit: true, error: { code: "job_failed", message: "x", params: {}, reference: "51c07be2" } });
    const { count } = api({
      "GET /api/imports/12/": [always(crash), always({ ...READY, status: "succeeded", invalid_rows: 0, imported_rows: 1 })],
      "POST /api/imports/12/commit/": () => json(202, { ...READY, status: "queued" }),
    });
    const u = await open("/import?job=12");
    const alert = (await screen.findByText(copy("en", "import.result_failed"))).closest("[role=alert]");
    expect(alert).toHaveTextContent(copy("en", "import.result_failed_body"));
    expect(alert).toHaveTextContent("Error code: job_failed Request ID: 51c07be2");
    await u.click(button("common.retry"));
    expect(await screen.findByText(copy("en", "import.result_ok"))).toBeInTheDocument();
    expect(count("POST /api/imports/12/commit/")).toBe(1);
    expect(screen.queryByRole("button", { name: copy("en", "import.download_errors") })).toBeNull();
  });

  test("a failed import that could be retried can be dropped for another file", async () => {
    const { count } = api({
      "GET /api/imports/12/": always(failed("job_failed", { can_commit: true })),
      "POST /api/imports/12/cancel/": () => json(200, { ...READY, status: "cancelled", can_commit: false }),
    });
    const u = await open("/import?job=12");
    await u.click(await screen.findByRole("button", { name: copy("en", "import.choose_other") }));
    expect(await screen.findByRole("heading", { level: 2, name: "Upload your file · Supplier parts" })).toHaveFocus();
    expect(count("POST /api/imports/12/cancel/")).toBe(1);
  });

  test("an out-of-date preview cannot be retried", async () => {
    api({ "GET /api/imports/12/": always(failed("stale_preview")) });
    await open("/import?job=12");
    expect(await screen.findByText("server text for stale_preview")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: copy("en", "common.retry") })).toBeNull();
    expect(screen.queryByRole("button", { name: copy("en", "import.choose_other") })).toBeNull();
    expect(button("import.start_new")).toBeInTheDocument();
  });

  test("a lost connection while it runs is said, and the watch goes on by itself", async () => {
    const running = { ...READY, status: "running" as const, can_commit: false };
    api({ "GET /api/imports/12/": [always(running), () => apiError(502, "bad_gateway"), always(PARTIAL)] });
    await open("/import?job=12");
    await screen.findByText(copy("en", "import.leave_note"));
    await tick(1000);
    expect(await screen.findByText(/Error code: bad_gateway/)).toBeInTheDocument();
    expect(screen.getByText(copy("en", "import.leave_note"))).toBeInTheDocument();
    await tick(5000);
    expect(await screen.findByText(copy("en", "import.result_partial"), { selector: "h3" })).toBeInTheDocument();
    expect(screen.queryByText(/Error code: bad_gateway/)).toBeNull();
  });

  test("a stalled job says so, is asked about less often, and shows its end without a click (S2-41)", async () => {
    const stalled = always({ ...READY, status: "running", can_commit: false, is_stalled: true });
    const { count } = api({ "GET /api/imports/12/": [stalled, stalled, always(failed("stalled"))] });
    await open("/import?job=12");
    expect(await screen.findByText(copy("en", "import.stalled"))).toBeInTheDocument();
    const asked = count("GET /api/imports/12/");
    await tick(10_000);
    expect(count("GET /api/imports/12/")).toBe(asked);
    await tick(25_000);
    expect(await screen.findByText(copy("en", "import.result_failed"))).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "import.stalled"))).toBeNull();
    const last = count("GET /api/imports/12/");
    await tick(60_000);
    expect(count("GET /api/imports/12/")).toBe(last); // it ended: nothing left to ask
  });

  test("a stalled job that recovers is followed to its end (S2-41)", async () => {
    const running = { ...READY, status: "running" as const, can_commit: false };
    api({ "GET /api/imports/12/": [always({ ...running, is_stalled: true }), always(running), always(PARTIAL)] });
    await open("/import?job=12");
    expect(await screen.findByText(copy("en", "import.stalled"))).toBeInTheDocument();
    await tick(15_000);
    await tick(1000);
    expect(await screen.findByText(copy("en", "import.result_partial"), { selector: "h3" })).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "import.stalled"))).toBeNull();
  });

  test.each(["/import?job=99", "/import?job=abc"])("%s is not found", async (route) => {
    api({ "GET /api/imports/99/": () => apiError(404, "not_found") });
    await open(route);
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "state.not_found_title") })).toBeInTheDocument();
  });
});

describe("recent imports", () => {
  test("every ending has words, and an import can be opened again", async () => {
    api({
      "GET /api/imports/": () => page([PARTIAL, { ...READY, id: 11, file_name: "b.csv" }, { ...JOB, id: 10, status: "expired" }, { ...JOB, id: 9, status: "cancelled" }]),
      "GET /api/imports/11/": always({ ...READY, id: 11 }),
    });
    const u = await open();
    const table = within(await screen.findByRole("region", { name: copy("en", "import.recent_title") }));
    for (const key of ["completed_with_rejections", "ready", "expired", "cancelled"] as const) {
      expect(table.getByText(copy("en", `import.status.${key}`))).toBeInTheDocument();
    }
    await u.click(table.getByRole("link", { name: "View: b.csv" }));
    expect(await screen.findByRole("heading", { level: 2, name: /^Review before importing/ })).toHaveFocus();
  });

  test("a stalled one in the list is followed too (S2-41)", async () => {
    api({ "GET /api/imports/": [() => page([{ ...READY, status: "running", is_stalled: true }]), () => page([failed("stalled")])] });
    await open();
    expect(await screen.findByText("Running")).toBeInTheDocument();
    await tick(15_000);
    expect(await screen.findByText(copy("en", "import.status.failed"))).toBeInTheDocument();
  });

  test("while one runs the list follows it", async () => {
    api({ "GET /api/imports/": [() => page([{ ...READY, status: "running" }]), () => page([PARTIAL])] });
    await open();
    expect(await screen.findByText("Running")).toBeInTheDocument();
    await tick(5000);
    expect(await screen.findByText(copy("en", "import.status.completed_with_rejections"))).toBeInTheDocument();
  });

  test("the last import failed: said here and on Items, with the file and the code", async () => {
    api({ "GET /api/imports/": () => page([failed("unreadable", { checked_at: null })]) });
    const u = await open("/items");
    const alert = (await screen.findByText(copy("en", "banner.failed_job_title"))).closest("[role=alert]") as HTMLElement;
    expect(alert).toHaveTextContent("Nothing was imported from partes.csv");
    expect(alert).toHaveTextContent("Error code: unreadable");
    await u.click(within(alert).getByRole("link", { name: copy("en", "import.recent_title") }));
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "import.title") })).toBeInTheDocument();
    expect(await screen.findByText(copy("en", "banner.failed_job_title"))).toBeInTheDocument();
  });

  test("a list that did not load is not an empty one", async () => {
    api({ "GET /api/imports/": () => apiError(500, "server_error") });
    await open();
    expect(await screen.findByText(copy("en", "state.load_failed_title"))).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "import.recent_empty"))).toBeNull();
  });
});
