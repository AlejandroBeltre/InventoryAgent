import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { setOnline } from "../api/connectivity";
import type { ProposalDetail, Role } from "../api/types";
import { api, open, page } from "../data/dataTestKit";
import { apiError, json, type Handler } from "../test/fetchMock";
import { copy, type Key } from "../test/render";
import { BUYER, CHECKS, DETAIL, EDITED, EDITED_RICE, LINE_FORECAST, OIL_LINE, RICE_LINE } from "./proposalFixtures";

const EDIT = "POST /api/proposals/1042/edit/";
const READ = "GET /api/proposals/1042/";
const LINES = "GET /api/proposal-lines/";
const RICE = "Arroz selecto";
const OIL = "Aceite de soya";
const WAITS: Partial<ProposalDetail> = { approve_refusal: "role", reject_refusal: "role", edit_refusal: null };

const text = (key: Key): string => copy("en", key);
const detail = (change: Partial<ProposalDetail>): Handler => () => json(200, { ...DETAIL, ...change });

function server(role: Role, routes: Record<string, Handler | Handler[]> = {}): ReturnType<typeof api> {
  return api(
    {
      [READ]: detail(role === "buyer" || role === "admin" ? WAITS : {}),
      [LINES]: () => page([RICE_LINE, OIL_LINE]),
      "GET /api/risk-checks/": () => page(CHECKS),
      "GET /api/proposals/": () => page([]),
      "GET /api/proposal-runs/": () => page([]),
      "GET /api/forecasts/81/": () => json(200, LINE_FORECAST),
      ...routes,
    },
    role,
  );
}

/** The answers after the edit: the first read is the old version, the later ones the new. */
const AFTER_EDIT = {
  [READ]: [detail(WAITS), detail({ ...EDITED, ...WAITS })],
  [LINES]: [() => page([RICE_LINE, OIL_LINE]), () => page([EDITED_RICE])],
  "GET /api/risk-checks/": [() => page(CHECKS), () => page([{ ...(CHECKS[0] as (typeof CHECKS)[number]), revision: 2 }])],
};

type User = Awaited<ReturnType<typeof open>>;
const editButton = (): Promise<HTMLElement> => screen.findByRole("button", { name: text("proposal.edit") });
async function startEditing(language?: "en" | "es"): Promise<User> {
  const u = await open("/proposals/1042", language);
  await u.click(await screen.findByRole("button", { name: copy(language ?? "en", "proposal.edit") }));
  return u;
}
const row = (name: string): HTMLElement => screen.getByRole("group", { name });
const field = (name: string): HTMLElement => within(row(name)).getByRole("textbox");
const changes = (): HTMLElement => screen.getByRole("region", { name: text("proposal.edit_changes") });
const press = (u: User, key: Key, name?: string): Promise<void> => u.click(within(name === undefined ? changes() : row(name)).getByRole("button", { name: new RegExp(`^${text(key).replace("{quantity}", ".*")}`) }));
async function fill(u: User, name: string, value: string): Promise<void> {
  await u.clear(field(name));
  if (value !== "") {
    await u.type(field(name), value);
  }
}
const sent = (calls: ReturnType<typeof api>["calls"]): unknown[] => calls.filter((call) => `${call.method} ${call.path}` === EDIT).map((call) => call.body);

beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2026-12-28T14:00:00Z"), toFake: ["Date"] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("editing an order", () => {
  test("a buyer changes a quantity and removes an item: only that is sent, with what they saw", async () => {
    const { calls } = server("buyer", { ...AFTER_EDIT, [EDIT]: () => json(200, EDITED) });
    const u = await startEditing();
    expect(field(RICE)).toHaveFocus();
    expect(field(RICE)).toHaveValue("30");
    // What describes the saved order is not there while it changes.
    expect(screen.queryByRole("region", { name: text("proposal.risk") })).toBeNull();
    expect(row(RICE)).toHaveTextContent("Whole packs only: 10 bags per box. Minimum order: 20 bags.");
    expect(row(RICE)).toHaveTextContent("The system proposed 30 bags.");
    expect(changes()).toHaveTextContent(text("proposal.edit_none"));

    await fill(u, RICE, "40");
    await press(u, "proposal.edit_remove", OIL);
    expect(row(OIL)).toHaveTextContent(text("proposal.edit_removed"));
    expect(within(row(OIL)).getByRole("button", { name: `${text("proposal.edit_undo")}: ${OIL}` })).toHaveFocus();
    expect(changes()).toHaveTextContent("$10,195.00 DOP");
    expect(changes()).toHaveTextContent("$9,820.00 DOP");
    expect(changes()).toHaveTextContent("1 quantity changed");
    expect(changes()).toHaveTextContent("1 item to remove");
    await press(u, "proposal.edit_save");

    expect(await screen.findByText(text("proposal.edited_toast"))).toBeInTheDocument();
    expect(sent(calls)).toEqual([{ content_hash: "v1:abc", lines: [{ line: 601, quantity: "40" }], remove: [602] }]);
    expect(await screen.findByRole("region", { name: text("proposal.removed_title") })).toHaveTextContent(OIL);
    expect(document.getElementById("main")).toHaveFocus();
    expect(screen.queryByRole("region", { name: text("proposal.edit_changes") })).toBeNull();
  });

  test("a quantity that the supplier does not accept is refused with the nearest ones, and never rounded", async () => {
    const { count } = server("buyer");
    const u = await startEditing();
    await fill(u, RICE, "45");
    await fill(u, OIL, "5");
    await press(u, "proposal.edit_save");
    const summary = screen.getByRole("alert");
    expect(summary).toHaveFocus();
    expect(summary).toHaveTextContent(`${RICE}: The supplier sells whole packs only. The nearest quantities are 40 bags and 50 bags.`);
    expect(summary).toHaveTextContent(`${OIL}: The minimum order of this supplier is 23 bottles. The smallest quantity in whole packs is 23 bottles.`);
    expect(field(RICE)).toHaveAttribute("aria-invalid", "true");
    expect(field(RICE)).toHaveValue("45");
    await u.click(within(row(RICE)).getByRole("button", { name: "Use 50 bags" }));
    expect(field(RICE)).toHaveValue("50");
    expect(field(RICE)).toHaveFocus();
    expect(field(RICE)).not.toHaveAttribute("aria-invalid");
    expect(screen.getByRole("alert")).not.toHaveTextContent(RICE);
    expect(count(EDIT)).toBe(0);
  });

  test("a text that is no quantity has no total, and removing the item takes the problem away", async () => {
    server("buyer");
    const u = await startEditing();
    await fill(u, OIL, "1,5");
    expect(within(changes()).getByText("\u2014")).toBeInTheDocument();
    await press(u, "proposal.edit_save");
    expect(screen.getByRole("alert")).toHaveTextContent(OIL);
    await press(u, "proposal.edit_remove", OIL);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(changes()).toHaveTextContent("$7,365.00 DOP");
    await press(u, "proposal.edit_undo", OIL);
    expect(field(OIL)).toHaveValue("1,5");
  });

  test.each([
    ["nothing changed", "proposal.edit_none", async (u: User) => fill(u, RICE, "30.0")],
    [
      "every item removed",
      "proposal.edit_last",
      async (u: User) => {
        await press(u, "proposal.edit_remove", RICE);
        await press(u, "proposal.edit_remove", OIL);
      },
    ],
  ] as const)("%s: nothing is sent", async (_name, message, act_) => {
    const { count } = server("admin");
    const u = await startEditing();
    await act_(u);
    await press(u, "proposal.edit_save");
    expect(screen.getByRole("alert")).toHaveTextContent(text(message));
    expect(screen.getByRole("alert")).toHaveFocus();
    expect(count(EDIT)).toBe(0);
  });

  test("the server has the last word on a quantity", async () => {
    server("buyer", { [EDIT]: () => apiError(400, "quantities_refused", "The supplier does not accept some of the quantities.", { lines: [{ line: 601, code: "not_whole_packs", message: "Whole packs, says the server.", nearest: ["36.000", "48.000"] }] }) });
    const u = await startEditing();
    await fill(u, RICE, "40");
    await press(u, "proposal.edit_save");
    expect(await screen.findByRole("alert")).toHaveTextContent(`${RICE}: Whole packs, says the server.`);
    await u.click(within(row(RICE)).getByRole("button", { name: "Use 48 bags" }));
    expect(field(RICE)).toHaveValue("48");
  });

  test("somebody else changed it: nothing was saved, and the current version is one press away", async () => {
    const { count } = server("buyer", { ...AFTER_EDIT, [EDIT]: () => apiError(409, "proposal_changed") });
    const u = await startEditing();
    await fill(u, RICE, "50");
    await press(u, "proposal.edit_save");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(text("err.proposal_changed_edit"));
    expect(alert).toHaveFocus();
    expect(count(READ)).toBe(1);
    await u.click(within(alert).getByRole("button", { name: text("proposal.reload") }));
    expect(await screen.findByText(text("proposal.edited_quantity"))).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("approved meanwhile: the API's words, and the page shows what is true now", async () => {
    server("buyer", { [READ]: [detail(WAITS), detail({ ...WAITS, state: "approved", edit_refusal: "proposal_not_waiting", approve_refusal: "proposal_not_waiting", reject_refusal: "proposal_not_waiting" })], [EDIT]: () => apiError(409, "proposal_not_waiting", "This proposal no longer waits for a decision.") });
    const u = await startEditing();
    await press(u, "proposal.edit_remove", OIL);
    await press(u, "proposal.edit_save");
    expect(await screen.findByRole("alert")).toHaveTextContent("This proposal no longer waits for a decision.");
    expect(await screen.findByText(text("proposal.approved_body"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text("proposal.edit") })).toBeNull();
  });

  test("a busy server or no connection keeps what was typed", async () => {
    const { calls } = server("buyer", { ...AFTER_EDIT, [EDIT]: [() => apiError(409, "proposal_busy", "Try again in a moment."), () => json(200, EDITED)] });
    const u = await startEditing();
    await fill(u, RICE, "40");
    await press(u, "proposal.edit_save");
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a moment.");
    expect(field(RICE)).toHaveValue("40");
    await press(u, "proposal.edit_save");
    expect(await screen.findByText(text("proposal.edited_toast"))).toBeInTheDocument();
    expect(sent(calls)).toHaveLength(2);
  });

  test("letting changes go asks first, and without changes it does not", async () => {
    const { count } = server("buyer");
    const u = await startEditing();
    await press(u, "dialog.discard");
    expect(await editButton()).toHaveFocus();
    await u.click(await editButton());
    await fill(u, RICE, "40");
    await press(u, "dialog.discard");
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: text("dialog.keep_editing") }));
    expect(field(RICE)).toHaveValue("40");
    // The way back to the list asks too.
    await u.click(within(document.querySelector(".crumb") as HTMLElement).getByRole("link"));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: text("dialog.keep_editing") }));
    await press(u, "dialog.discard");
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: text("dialog.discard") }));
    expect(await editButton()).toHaveFocus();
    await u.click(await editButton());
    expect(field(RICE)).toHaveValue("30");
    await fill(u, RICE, "40");
    await u.click(within(document.querySelector(".crumb") as HTMLElement).getByRole("link"));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: text("dialog.discard") }));
    expect(await screen.findByRole("heading", { level: 1, name: text("proposal.title") })).toBeInTheDocument();
    expect(count(EDIT)).toBe(0);
  });

  test("every link to another page asks before the changes are lost", async () => {
    server("buyer");
    const u = await startEditing();
    await fill(u, RICE, "40");
    const closing = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(closing);
    expect(closing.defaultPrevented).toBe(true);
    await u.click(screen.getByRole("link", { name: /Items$/ }));
    await u.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: text("dialog.discard") }));
    expect(await screen.findByRole("heading", { level: 1, name: text("items.title") })).toBeInTheDocument();
  });

  test("a newer version that loads under the form does not change what is sent", async () => {
    const { calls, count } = server("buyer", { ...AFTER_EDIT, [EDIT]: () => apiError(409, "proposal_changed") });
    const u = await startEditing();
    await fill(u, RICE, "50");
    await u.click(screen.getByRole("button", { name: "Español" })); // reads the page again, in the other language
    await waitFor(() => {
      expect(count(READ)).toBe(2);
    });
    const save = await screen.findByRole("button", { name: copy("es", "proposal.edit_save") });
    expect(screen.getByRole("group", { name: OIL })).toBeInTheDocument();
    await u.click(save);
    expect(await screen.findByRole("alert")).toHaveTextContent(copy("es", "err.proposal_changed_edit"));
    expect(sent(calls)).toEqual([{ content_hash: "v1:abc", lines: [{ line: 601, quantity: "50" }], remove: [] }]);
  });

  test.each([500, 504])("after a save that failed with %i it never says that nothing was saved", async (status) => {
    server("buyer", { [EDIT]: [() => apiError(status, "server_error"), () => apiError(409, "proposal_changed")] });
    const u = await startEditing();
    await fill(u, RICE, "40");
    await press(u, "proposal.edit_save");
    await screen.findByRole("alert");
    expect(field(RICE)).toHaveValue("40");
    await press(u, "proposal.edit_save");
    expect(await screen.findByRole("button", { name: text("proposal.reload") })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(text("err.proposal_changed"));
    expect(screen.getByRole("alert")).not.toHaveTextContent("Nothing was saved");
  });

  test("offline it cannot be started", async () => {
    server("buyer");
    const u = await open("/proposals/1042");
    const opener = await editButton();
    act(() => {
      setOnline(false);
    });
    expect(opener).toHaveAttribute("aria-disabled", "true");
    await u.click(opener);
    expect(screen.queryByRole("region", { name: text("proposal.edit_changes") })).toBeNull();
  });

  test("in Spanish", async () => {
    server("buyer");
    const u = await startEditing("es");
    await fill(u, RICE, "45");
    await u.click(screen.getByRole("button", { name: copy("es", "proposal.edit_save") }));
    expect(screen.getByRole("alert")).toHaveTextContent("El proveedor vende solo empaques completos. Las cantidades más cercanas son 40 bolsas y 50 bolsas.");
    expect(row(RICE)).toHaveTextContent("Pedido mínimo: 20 bolsas.");
  });
});

describe("an order that was edited", () => {
  const edited = { [READ]: detail(EDITED), [LINES]: () => page([EDITED_RICE]), "GET /api/risk-checks/": () => page([]) };

  test.each(["approver", "viewer"] as const)("the %s sees every change, and cannot edit", async (role) => {
    server(role, edited);
    await open("/proposals/1042");
    const line = (await screen.findByRole("heading", { name: RICE })).closest("li") as HTMLElement;
    expect(line).toHaveTextContent(text("proposal.edited_quantity"));
    expect(line).toHaveTextContent("40 bags");
    expect(line).toHaveTextContent("The system proposed 30 bags.");
    expect(line).toHaveTextContent("This is the calculation of the system. A person changed the quantity to 40 bags.");
    const removed = screen.getByRole("region", { name: text("proposal.removed_title") });
    expect(removed).toHaveTextContent("The system proposed 46 bottles.");
    expect(screen.getByRole("region", { name: text("proposal.decision_title") })).toHaveTextContent(`Last editedDec 28, 2026, 3:20 PM${BUYER.email}`);
    expect(screen.queryByRole("button", { name: text("proposal.edit") })).toBeNull();
  });

  test("one that nobody edited says nothing about edits", async () => {
    server("approver");
    await open("/proposals/1042");
    await screen.findByRole("heading", { name: RICE });
    await waitFor(() => {
      expect(document.getElementById("main")).not.toHaveTextContent(text("proposal.edited_on"));
    });
    expect(screen.queryByText(text("proposal.edited_quantity"))).toBeNull();
    expect(screen.queryByRole("region", { name: text("proposal.removed_title") })).toBeNull();
  });

  test("a buyer reads that they may edit it, but not decide", async () => {
    server("buyer");
    await open("/proposals/1042");
    expect(await screen.findByText("Your role (Buyer) can edit this proposal. Only the Approver role can approve or reject it.")).toBeInTheDocument();
  });
});
