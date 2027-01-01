import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { setOnline } from "../api/connectivity";
import type { ProposalDetail, RiskCheck, Role } from "../api/types";
import { api, button, open, page, queryOf } from "../data/dataTestKit";
import { apiError, json, mfaStatus, type Handler } from "../test/fetchMock";
import { copy, type Key } from "../test/render";
import { APPROVED, APPROVER, BUYER, cancelledFrom, CANCELLED_BEFORE, CHECKS, DETAIL, LINE_FORECAST, OIL_LINE, OVER_BUDGET, PROPOSAL, placedAs, PROPOSAL_RUN, RICE_LINE, TO_PLACE, UNPLANNED } from "./proposalFixtures";

const APPROVE = "POST /api/proposals/1042/approve/";
const REJECT = "POST /api/proposals/1042/reject/";
const CANCEL = "POST /api/proposals/1042/cancel/";
const PLACE = "POST /api/proposals/1042/mark-ordered/";
const PDF = "GET /api/proposals/1042/pdf/";
const READ = "GET /api/proposals/1042/";
const GENERATE = "POST /api/proposal-runs/";
const NO_RUNS = { "GET /api/proposal-runs/": () => page([]) };

type Routes = Record<string, Handler | Handler[]>;

/** The proposal pages, as the API answers this role. */
function server(role: Role, routes: Routes = {}): ReturnType<typeof api> {
  return api(
    {
      "GET /api/proposal-runs/": () => page([PROPOSAL_RUN]),
      "GET /api/proposals/": () => page([{ ...PROPOSAL, created_by_me: role === "buyer" }]),
      "GET /api/item-plans/": () => page(UNPLANNED),
      [READ]: () => json(200, DETAIL),
      "GET /api/proposal-lines/": () => page([RICE_LINE, OIL_LINE]),
      "GET /api/risk-checks/": () => page(CHECKS),
      "GET /api/forecasts/81/": () => json(200, LINE_FORECAST),
      "GET /api/auth/mfa/status/": () => json(200, mfaStatus()),
      "POST /api/auth/mfa/step-up/": () => json(200, { verified_at: "2026-12-28T14:00:00Z" }),
      ...routes,
    },
    role,
  );
}

const detail = (change: Partial<ProposalDetail>): Handler => () => json(200, { ...DETAIL, ...change });
const checks = (change: (check: RiskCheck) => RiskCheck | null): Handler => () => page(CHECKS.map(change).filter((check) => check !== null));
/** The order is over budget, so it is high risk. */
const HIGH: Routes = { [READ]: detail({ risk_severity: "HIGH", high_risk_checks: 1 }), "GET /api/risk-checks/": checks((check) => (check.kind === "BUDGET_CAP" ? { ...check, ...OVER_BUDGET } : check)) };

const text = (key: Key): string => copy("en", key);
const card = (): Promise<HTMLElement> => screen.findByRole("region", { name: text("proposal.decision_title") });
const risks = (): Promise<HTMLElement> => screen.findByRole("region", { name: text("proposal.risk") });
const dialog = (): HTMLElement => screen.getByRole("dialog");
const reason = (): HTMLElement => within(dialog()).getByRole("textbox");
const bodies = (calls: ReturnType<typeof api>["calls"], key: string): unknown[] => calls.filter((call) => `${call.method} ${call.path}` === key).map((call) => call.body);

beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2026-12-28T14:00:00Z"), toFake: ["Date"] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("review queue", () => {
  test("an approver sees what waits, the soonest to expire first, and reviews it", async () => {
    const { calls } = server("approver");
    await open("/proposals");
    const row = (await screen.findByText("Molinos del Cibao")).closest("tr") as HTMLElement;
    expect(row).toHaveTextContent("Proposal 1042");
    expect(row).toHaveTextContent("$10,195.00 DOP");
    expect(row).toHaveTextContent("7 days left");
    expect(row).toHaveTextContent("1 warning");
    expect(row).toHaveTextContent("1 check not done");
    expect(row).not.toHaveTextContent(text("proposal.by_you"));
    expect(within(row).getByRole("link", { name: "Review: Molinos del Cibao, Proposal 1042" })).toHaveAttribute("href", "/proposals/1042");
    expect(queryOf(calls.find((call) => call.path.startsWith("/api/proposals/"))?.path ?? "")).toEqual({ waiting: "true", ordering: "expires_at" });
    expect(screen.getByText(/Items checked: 16. To order: 8. No order needed: 3./)).toBeInTheDocument();
    expect(screen.getByText("5 items could not be planned")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text("proposal.generate") })).toBeNull();
  });

  test.each([
    ["high risk first", { risk_severity: "HIGH", high_risk_checks: 1 }, "High risk 1 warning 1 check not done"],
    ["nothing found", { risk_severity: null, medium_risk_checks: 0, unchecked_risk_checks: 0 }, "No warnings"],
    ["a check that is missing is never nothing", { risk_severity: "HIGH", risk_checked: false, medium_risk_checks: 0, unchecked_risk_checks: 0 }, "High risk"],
  ] as const)("risk column: %s", async (_name, change, shown) => {
    server("approver", { "GET /api/proposals/": () => page([{ ...PROPOSAL, ...change }]) });
    await open("/proposals");
    const cell = (await screen.findByText("Molinos del Cibao")).closest("tr")?.querySelector("td:nth-child(4)") as HTMLElement;
    cell.querySelectorAll(".mi").forEach((icon) => icon.remove());
    expect([...(cell.querySelector(".pills")?.children ?? [cell])].map((pill) => pill.textContent).join(" ")).toBe(shown);
  });

  test("a buyer sees their own, and generating asks first and says what it cancels", async () => {
    const { calls, count } = server("buyer", { [GENERATE]: () => json(201, { ...PROPOSAL_RUN, id: 6 }), "GET /api/proposals/": () => page([{ ...PROPOSAL, created_by_me: true }], 4) });
    const u = await open("/proposals?tab=decided");
    const row = (await screen.findByText("Molinos del Cibao")).closest("tr") as HTMLElement;
    expect(row).toHaveTextContent("Created by you");
    await u.click(button("proposal.generate"));
    const question = screen.getByRole("alertdialog");
    expect(question).toHaveTextContent(text("proposal.generate_body"));
    expect(await within(question).findByText(/^4 proposals still to review will be cancelled/)).toBeInTheDocument();
    expect(count(GENERATE)).toBe(0);
    await u.click(within(question).getByRole("button", { name: text("proposal.generate") }));
    expect(await screen.findByText("4 proposals generated")).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(count(GENERATE)).toBe(1);
    expect(calls.some((call) => queryOf(call.path)["run"] === "6")).toBe(true);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: text("proposal.tab_review") })).toHaveAttribute("aria-selected", "true");
    });
    expect(await screen.findByRole("link", { name: /^View: Molinos/ })).toBeInTheDocument();
  });

  test("a refusal to generate is shown as the API words it, with its code", async () => {
    server("admin", { [GENERATE]: () => apiError(409, "forecast_run_outdated", "The latest forecast is from an earlier week.") });
    const u = await open("/proposals");
    await u.click(await screen.findByRole("button", { name: text("proposal.generate") }));
    const question = screen.getByRole("alertdialog");
    const confirm = within(question).getByRole("button", { name: text("proposal.generate") });
    await waitFor(() => {
      expect(confirm).not.toHaveAttribute("aria-disabled");
    });
    await u.click(confirm);
    const alert = await within(question).findByRole("alert");
    expect(alert).toHaveTextContent("The latest forecast is from an earlier week.");
    expect(alert).toHaveTextContent("Error code: forecast_run_outdated");
    expect(alert).toHaveFocus();
  });

  test("nothing is generated while it is unknown what it would cancel", async () => {
    const { count } = server("admin", { "GET /api/proposals/": () => apiError(500, "server_error") });
    const u = await open("/proposals?tab=none");
    await u.click(await screen.findByRole("button", { name: text("proposal.generate") }));
    const question = screen.getByRole("alertdialog");
    expect(await within(question).findByText(text("state.load_failed_title"))).toBeInTheDocument();
    await u.click(within(question).getByRole("button", { name: text("proposal.generate") }));
    expect(count(GENERATE)).toBe(0);
  });

  test("history has every other state, the last change first, and filters by one", async () => {
    const { calls } = server("viewer", { "GET /api/proposals/": () => page([{ ...PROPOSAL, state: "rejected", state_changed_at: "2026-12-28T15:00:00Z" }]) });
    const u = await open("/proposals");
    await u.click(await screen.findByRole("tab", { name: text("proposal.tab_decided") }));
    const table = await screen.findByRole("table", { name: text("proposal.tab_decided") });
    expect(within(table).getByText("Rejected")).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: /^View: Molinos/ })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(text("field.status")), { target: { value: "rejected" } });
    await waitFor(() => {
      expect(queryOf(calls.at(-1)?.path ?? "")).toEqual({ waiting: "false", state: "rejected", ordering: "-state_changed_at" });
    });
  });

  test("items without an order say why, in the words of the API, for the shown run", async () => {
    const { calls } = server("approver");
    await open("/proposals?tab=none");
    const flour = (await screen.findByText("HAR-010")).closest("tr") as HTMLElement;
    expect(flour).toHaveTextContent("Insufficient data");
    expect(flour).toHaveTextContent("There is no forecast for this item.");
    expect(screen.getByText("SAL-001").closest("tr")).toHaveTextContent("No order needed");
    expect(queryOf(calls.at(-1)?.path ?? "")).toEqual({ run: "5", ordered: "false", ordering: "item_sku" });
    expect(screen.queryByText("5 items could not be planned")).toBeNull();
  });

  test.each<[string, Role, Routes, string, Key, boolean]>([
    ["nothing waits", "approver", { "GET /api/proposals/": () => page([]) }, "/proposals", "proposal.none_body", false],
    ["no history", "buyer", { "GET /api/proposals/": () => page([]) }, "/proposals?tab=decided", "proposal.none_earlier", true],
    ["every item ordered", "viewer", { "GET /api/item-plans/": () => page([]) }, "/proposals?tab=none", "proposal.none_unordered", false],
    ["never generated, for a buyer", "buyer", NO_RUNS, "/proposals", "proposal.never_body", true],
    ["never generated, for a viewer", "viewer", NO_RUNS, "/proposals", "proposal.never_read_only", false],
  ])("empty: %s", async (_name, role, routes, route, key, generates) => {
    server(role, routes);
    await open(route);
    expect(await screen.findByText(text(key))).toBeInTheDocument();
    expect(screen.queryAllByRole("button", { name: text("proposal.generate") })).toHaveLength(generates ? 1 : 0);
  });

  test("a list that did not load is never an empty one", async () => {
    server("approver", { "GET /api/proposals/": () => apiError(500, "server_error") });
    await open("/proposals");
    expect(await screen.findByText(text("state.load_failed_title"))).toBeInTheDocument();
    expect(screen.queryByText(text("proposal.none_title"))).toBeNull();
  });
});

describe("one proposal", () => {
  test("every risk check is accounted for, the worst first, with the reasons of the API", async () => {
    server("approver", {
      "GET /api/risk-checks/": checks((check) =>
        check.kind === "BUDGET_CAP" ? { ...check, ...OVER_BUDGET } : check.kind === "DUPLICATE" && check.line === RICE_LINE.id ? { ...check, status: "FAILED", severity: "HIGH", message: "This check failed with an error." } : check.kind === "NEW_SUPPLIER" ? null : check,
      ),
    });
    await open("/proposals/1042");
    const boxes = within(await risks()).getAllByRole("listitem");
    expect(boxes.map((box) => box.className)).toEqual(["flag-high", "flag-failed", "flag-medium", "flag-unchecked", "flag-unchecked"]);
    expect(boxes[0]).toHaveTextContent("This order exceeds the monthly budget (18,000 of 15,000).");
    expect(boxes[1]).toHaveTextContent(/Check failed.*Possible duplicate order.*Arroz selecto/);
    expect(boxes[2]).toHaveTextContent("The unit cost of 61.52 is 15% above the typical 53.5.");
    expect(boxes[3]).toHaveTextContent("this item has no forecast");
    // The API sent no outcome for this one: it says so and is never among the checks that passed.
    expect(boxes[4]).toHaveTextContent(/Not checked.*New supplier$/);
    expect(await risks()).toHaveTextContent("No problem found: split orders to one supplier.");
  });

  test("an order that was high risk before says why, also when approving, and takes a normal approval", async () => {
    const was = [
      { id: 11, kind: "BUDGET_CAP", item_name: null, message: "This order exceeds the monthly budget (18,000 of 15,000).", found_at: "2026-12-28T13:10:00Z", cleared_at: "2026-12-28T15:45:00Z", edited_by: null },
      { id: 12, kind: "QUANTITY", item_name: "Arroz selecto", message: "Too much.", found_at: "2026-12-28T13:10:00Z", cleared_at: "2026-12-28T15:20:00Z", edited_by: { id: 8, email: "carla.nunez@costanorte.example" } },
    ] as const;
    server("approver", { [READ]: detail({ revision: 1, earlier_high_risks: [...was] }) });
    const u = await open("/proposals/1042");
    const note = within(await risks()).getByRole("note");
    const entries = within(note).getAllByRole("listitem");
    expect(note).toHaveTextContent(text("proposal.earlier_title"));
    expect(entries).toHaveLength(2);
    expect(entries[0]).toHaveTextContent(/^Budget cap.*18,000 of 15,000.*Found: Dec 28, 2026.*No longer high risk: Dec 28, 2026.*when the checks ran again$/);
    expect(entries[1]).toHaveTextContent(/^Quantity against the forecast \u00B7 Arroz selecto.*after carla\.nunez@costanorte\.example edited the order$/);

    await u.click(screen.getByRole("button", { name: text("proposal.approve") }));
    expect(within(dialog()).getByRole("note")).toHaveTextContent("18,000 of 15,000");
    expect(reason()).toBeInTheDocument(); // a reason, no justification
    await u.click(within(dialog()).getByRole("button", { name: text("common.cancel") }));
    await u.click(screen.getByRole("button", { name: text("proposal.reject") }));
    expect(within(dialog()).queryByRole("note")).toBeNull();
  });

  test("the first item with a flag shows its reasoning, and only one at a time", async () => {
    const { count } = server("approver");
    const u = await open("/proposals/1042");
    const oil = await screen.findByRole("button", { name: "Hide reasoning: Aceite de soya" });
    expect(oil).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(OIL_LINE.explanation)).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "Maximum set for this item" }).closest("tr")).toHaveTextContent("50 bottles");
    expect(screen.getByRole("rowheader", { name: "Above the maximum after rounding up" }).closest("tr")).toHaveTextContent("4 bottles");
    expect(screen.getByText("Lead time: 5 days. Formula: min-max-1.")).toBeInTheDocument();
    expect(count("GET /api/forecasts/81/")).toBe(0); // a manual rule has no forecast

    await u.click(screen.getByRole("button", { name: "Show reasoning: Arroz selecto" }));
    expect(screen.queryByText(OIL_LINE.explanation)).toBeNull();
    expect(screen.getByText(RICE_LINE.explanation)).toBeInTheDocument();
    const table = screen.getByRole("table", { name: text("proposal.why_quantity") });
    expect(within(table).getAllByRole("row").map((row) => row.textContent)).toEqual([
      "Expected demand, Dec 28, 2026 to Jan 10, 202742.5 bags",
      "Needed for a 95% service level58.25 bags",
      "In stock (counted on Dec 26, 2026, plus later movements)34 bags",
      "Already on order0 bags",
      "Missing24.25 bags",
      "To order: 3 \u00D7 10 (minimum order 20)30 bags",
    ]);
    expect(screen.getByText("Lead time: 7 days. Review period: 7 days. Model: naive. Formula: reorder-1.")).toBeInTheDocument();
    // The chart is of the forecast that the plan names, with the same numbers in a table.
    expect(await screen.findByRole("img", { name: /weekly sales/i })).toBeInTheDocument();
    expect(count("GET /api/forecasts/81/")).toBe(1);
    expect(screen.getByRole("table", { name: text("forecast.weeks_title"), hidden: true })).toHaveTextContent("Dec 28, 20261521.328");
  });

  test("the items show how they were planned and what is doubtful", async () => {
    server("approver");
    await open("/proposals/1042");
    const rice = (await screen.findByRole("heading", { name: "Arroz selecto" })).closest("li") as HTMLElement;
    expect(rice).toHaveTextContent("Tier 1: Baseline");
    expect(rice).toHaveTextContent("Low confidence");
    expect(rice).toHaveTextContent("$7,365.00 DOP");
    const oil = screen.getByRole("heading", { name: "Aceite de soya" }).closest("li") as HTMLElement;
    expect(oil).toHaveTextContent("Manual rule");
    expect(oil).toHaveTextContent(text("forecast.status_stock"));
    expect(oil).toHaveTextContent("$61.5217 DOP");
    expect(oil).not.toHaveTextContent("Tier 0");
  });

  test("contents of two revisions are never mixed: they are read again", async () => {
    const next = { ...DETAIL, revision: 2, content_hash: "v1:new" };
    const atTwo = <T extends object>(rows: T[], name: string): Handler => () => page(rows.map((row) => ({ ...row, [name]: 2 })));
    const { count, calls } = server("approver", {
      [READ]: [() => json(200, DETAIL), () => json(200, next)],
      "GET /api/proposal-lines/": atTwo([RICE_LINE, OIL_LINE], "proposal_revision"),
      "GET /api/risk-checks/": atTwo(CHECKS, "revision"),
      [REJECT]: () => json(200, { ...next, state: "rejected" }),
    });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.reject") }));
    expect(count(READ)).toBe(2);
    await u.type(reason(), "Too much");
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.reject") }));
    await waitFor(() => {
      expect(bodies(calls, REJECT)).toEqual([{ reason: "Too much", content_hash: "v1:new" }]);
    });
  });

  test("a missing one is a page that says so", async () => {
    server("viewer", { [READ]: () => apiError(404, "not_found") });
    await open("/proposals/1042");
    expect(await screen.findByRole("heading", { name: text("state.not_found_title") })).toBeInTheDocument();
  });

  test("in Spanish", async () => {
    const { calls } = server("viewer", { [READ]: detail({ approve_refusal: "role", reject_refusal: "role", earlier_high_risks: [{ id: 11, kind: "BUDGET_CAP", item_name: null, message: "Este pedido supera el presupuesto.", found_at: "2026-12-28T13:10:00Z", cleared_at: "2026-12-28T15:45:00Z", edited_by: null }] }) });
    await open("/proposals/1042", "es");
    expect(await screen.findByRole("note")).toHaveTextContent(/Antes, esta orden era de riesgo alto.*Tope de presupuesto.*Detectado: .*al repetir los controles$/);
    expect(await screen.findByText(/^Su rol \(.+\) puede leer esta propuesta/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ver el cálculo: Arroz selecto" })).toBeInTheDocument();
    expect(calls.find((call) => call.path === "/api/proposals/1042/")?.headers.get("Accept-Language")).toBe("es");
  });
});

describe("who may decide", () => {
  test.each<[string, Role, Partial<ProposalDetail>, Key | null, Key[]]>([
    ["an approver", "approver", {}, null, ["proposal.approve", "proposal.reject"]],
    ["an approver of high-risk orders", "approver", { risk_severity: "HIGH" }, "proposal.risky_note", ["proposal.approve", "proposal.reject"]],
    ["an approver without that permission", "approver", { risk_severity: "HIGH", approve_refusal: "high_risk" }, "proposal.why.elevated", ["proposal.reject"]],
    ["something was deactivated", "approver", { approve_refusal: "proposal_inactive" }, "proposal.why.inactive", ["proposal.reject"]],
    ["the creator", "buyer", { approve_refusal: "creator", reject_refusal: "creator" }, "proposal.why.creator", []],
    ["an editor", "approver", { approve_refusal: "editor", reject_refusal: "editor" }, "proposal.why.editor", []],
    ["another role", "viewer", { approve_refusal: "role", reject_refusal: "role" }, "proposal.why.role", []],
  ])("%s", async (_name, role, change, note, buttons) => {
    server(role, { [READ]: detail(change) });
    await open("/proposals/1042");
    const region = await card();
    expect(within(region).queryAllByRole("button").map((each) => each.textContent)).toEqual(buttons.map(text));
    const status = within(region).queryByRole("status");
    if (note === null) {
      expect(status).toBeNull();
    } else {
      expect(status).toHaveTextContent(text(note).replace("{role}", text(`role.${role}`)));
    }
  });

  test("offline, nothing can be decided", async () => {
    server("approver");
    const u = await open("/proposals/1042");
    const approve = await screen.findByRole("button", { name: text("proposal.approve") });
    act(() => {
      setOnline(false);
    });
    expect(approve).toHaveAttribute("aria-disabled", "true");
    await u.click(approve);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("approve and reject", () => {
  const decided = { state: "approved", approve_refusal: "proposal_not_waiting", reject_refusal: "proposal_not_waiting", approval: { id: 1, approved_by: APPROVER, approved_at: "2026-12-28T14:02:00Z", reason: "Needed\nfor March", justification: "", revision: 1, risk_severity: null, content_hash: "v1:abc", voided_at: null, voided_by: null } } as const;

  test("approving needs a reason and a code, names what was shown, and then shows the result", async () => {
    const { calls, count } = server("approver", { [READ]: [detail({}), detail(decided)], [APPROVE]: [() => apiError(403, "step_up_required"), detail(decided)] });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.approve") }));
    expect(dialog()).toHaveTextContent("Molinos del Cibao");
    expect(dialog()).toHaveTextContent(text("proposal.approve_note"));
    expect(reason()).toHaveFocus();
    const submit = within(dialog()).getByRole("button", { name: text("proposal.approve") });
    await u.click(submit);
    expect(reason()).toHaveAccessibleDescription(expect.stringContaining(text("val.required")));
    expect(count(APPROVE)).toBe(0);

    await u.type(reason(), "  Needed{Enter}for March ");
    await u.click(submit);
    const code = await screen.findByLabelText(new RegExp(`^${text("mfa.code")}`));
    await u.type(code, "123456");
    await u.click(button("stepup.submit"));

    const region = await card();
    await waitFor(() => {
      expect(region).toHaveTextContent(APPROVER.email);
    });
    const sent = { reason: "Needed\nfor March", content_hash: "v1:abc", revision: 1 };
    expect(bodies(calls, APPROVE)).toEqual([sent, sent]);
    expect(within(region).queryByRole("button")).toBeNull();
    expect(screen.getByText(text("proposal.approved_toast"))).toBeInTheDocument();
    expect(screen.getByText(text("proposal.approved_body"))).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.getElementById("main")).toHaveFocus();
  });

  test("a high-risk order repeats what makes it one, and asks for a justification", async () => {
    const risky = { risk_severity: "HIGH", high_risk_checks: 1 } as const;
    const approved = detail({ ...decided, ...risky, approval: { ...decided.approval, reason: "", justification: "Agreed with finance", risk_severity: "HIGH" } });
    const { calls } = server("approver", {
      ...HIGH,
      [READ]: [detail(risky), approved],
      [APPROVE]: [() => apiError(400, "invalid_request", "x", { errors: { justification: [{ message: "Write why it is right.", code: "invalid" }] } }), approved],
    });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.approve") }));
    expect(reason()).toHaveAccessibleName(expect.stringContaining(text("proposal.justification")));
    expect(within(dialog()).getAllByRole("listitem")).toHaveLength(1);
    expect(dialog()).toHaveTextContent("This order exceeds the monthly budget");
    await u.type(reason(), "Agreed with finance");
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.approve") }));
    expect(await within(dialog()).findByText("Write why it is right.")).toBeInTheDocument();
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.approve") }));
    const region = screen.getByRole("region", { name: text("proposal.decision_title") });
    await waitFor(() => {
      expect(region).toHaveTextContent("JustificationAgreed with finance");
    });
    const sent = { justification: "Agreed with finance", content_hash: "v1:abc", revision: 1 };
    expect(bodies(calls, APPROVE)).toEqual([sent, sent]);
  });

  test("closing a dialog decides nothing and keeps its text, one for each verdict", async () => {
    const { calls } = server("approver", { [REJECT]: () => apiError(403, "step_up_required") });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.reject") }));
    await u.type(reason(), "Price too high");
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.reject") }));
    await screen.findByLabelText(new RegExp(`^${text("mfa.code")}`));
    await u.click(button("common.cancel"));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    await u.click(button("proposal.approve"));
    expect(reason()).toHaveValue("");
    await u.click(button("common.cancel"));
    await u.click(button("proposal.reject"));
    expect(reason()).toHaveValue("Price too high");
    expect(bodies(calls, REJECT)).toHaveLength(1);
  });

  test("a text that is too long is not sent, and what the API says about it is shown", async () => {
    const { count } = server("approver", { [REJECT]: () => apiError(400, "invalid_request", "x", { errors: { reason: [{ message: "Control characters are not allowed.", code: "invalid" }] } }) });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.reject") }));
    fireEvent.change(reason(), { target: { value: "x".repeat(1001) } });
    const submit = within(dialog()).getByRole("button", { name: text("proposal.reject") });
    await u.click(submit);
    expect(dialog()).toHaveTextContent("Use 1,000 characters or fewer.");
    expect(count(REJECT)).toBe(0);
    fireEvent.change(reason(), { target: { value: "\u{1F4E6}".repeat(1000) } });
    await u.click(submit);
    expect(await within(dialog()).findByText("Control characters are not allowed.")).toBeInTheDocument();
  });

  test.each([
    ["proposal_changed", text("err.proposal_changed")],
    ["risk_changed", "The risk checks have a new result."],
  ])("%s: nothing is decided until the current version is on the screen", async (code, shown) => {
    const { calls, count } = server("approver", {
      [READ]: [detail({}), detail({ content_hash: "v1:new", revision: 2 })],
      "GET /api/proposal-lines/": [() => page([RICE_LINE, OIL_LINE]), () => page([RICE_LINE, OIL_LINE].map((line) => ({ ...line, proposal_revision: 2 })))],
      "GET /api/risk-checks/": [() => page(CHECKS), () => page(CHECKS.map((check) => ({ ...check, revision: 2 })))],
      [APPROVE]: [() => apiError(409, code, "The risk checks have a new result."), detail(decided)],
    });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.approve") }));
    await u.type(reason(), "Fine");
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.approve") }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveFocus();
    expect(alert).toHaveTextContent(shown);
    expect(alert).toHaveTextContent(`Error code: ${code}`);
    expect(count(READ)).toBe(1);
    await u.click(button("proposal.reload"));
    await waitFor(() => {
      expect(button("proposal.approve")).not.toHaveAttribute("aria-disabled");
    });
    expect(screen.queryByRole("alert")).toBeNull();
    await u.click(button("proposal.approve"));
    expect(reason()).toHaveValue("Fine");
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.approve") }));
    await waitFor(() => {
      expect(bodies(calls, APPROVE).at(-1)).toEqual({ reason: "Fine", content_hash: "v1:new", revision: 2 });
    });
  });

  test("decided by a colleague in the meantime: the API's words, and the page shows the new state", async () => {
    server("approver", { [READ]: [detail({}), detail(decided)], [APPROVE]: () => apiError(409, "proposal_not_waiting", "This proposal no longer waits for a decision.") });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.approve") }));
    await u.type(reason(), "Fine");
    await u.click(within(dialog()).getByRole("button", { name: text("proposal.approve") }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This proposal no longer waits for a decision.");
    expect(await screen.findByText(text("proposal.approved_body"))).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Error code: proposal_not_waiting");
  });
});

describe("cancel an approved or ordered order", () => {
  const ordered: ProposalDetail = { ...APPROVED, state: "ordered" };
  const submit = (): HTMLElement => within(dialog()).getByRole("button", { name: text("proposal.cancel") });

  test.each([
    ["approved", APPROVED, [], "warning"],
    ["ordered", ordered, [text("proposal.cancel_ordered_title")], "info"],
  ] as const)("%s: it says what that means, needs a reason and a code, and sends what was on the screen", async (state, shown, warnings, otherKind) => {
    const { calls, count } = server("buyer", { [READ]: [() => json(200, shown), () => json(200, cancelledFrom(state, "Out of stock"))], [CANCEL]: [() => apiError(403, "step_up_required"), () => json(200, {})] });
    const u = await open("/proposals/1042");
    const opener = await screen.findByRole("button", { name: text("proposal.cancel") });
    expect(within(await card()).getAllByRole("button")).toEqual([opener]);
    await u.click(opener);
    expect(reason()).toHaveFocus();
    expect(within(dialog()).getByRole("button", { name: text("proposal.cancel_keep") })).toBeInTheDocument();
    expect(within(dialog()).queryByRole("button", { name: text("common.cancel") })).toBeNull();
    expect(within(dialog()).queryAllByRole("heading", { level: 3 }).map((each) => each.textContent)).toEqual(warnings);
    expect(within(dialog()).getAllByRole("listitem").map((each) => each.textContent)).toEqual([text("proposal.cancel_final"), ...(state === "approved" ? [text("proposal.cancel_supplier")] : []), text("proposal.cancel_again")]);
    expect(dialog()).toHaveAccessibleDescription(expect.stringContaining(text("proposal.cancel_final")));
    await u.click(submit());
    expect(dialog()).toHaveTextContent(text("val.required"));
    expect(count(CANCEL)).toBe(0);

    await u.type(reason(), " Out of stock ");
    await u.click(submit());
    await u.type(await screen.findByLabelText(new RegExp(`^${text("mfa.code")}`)), "123456");
    expect(screen.queryByRole("button", { name: text("common.cancel") })).toBeNull();
    await u.click(button("stepup.submit"));

    const title = await screen.findByText(text("proposal.cancelled_person_title"));
    const banner = title.closest(".banner") as HTMLElement;
    expect(banner).toHaveTextContent(`${BUYER.email} cancelled this order on Dec 28, 2026.`);
    expect(banner).toHaveTextContent(text(`proposal.cancelled_from.${state}`));
    expect(banner).not.toHaveClass(`banner-${otherKind}`);
    const region = await card();
    expect(region).toHaveTextContent(`Cancelled by${BUYER.email}`);
    expect(region).toHaveTextContent("Out of stock");
    expect(region).not.toHaveTextContent("Approved by");
    expect(within(region).queryByRole("button")).toBeNull();
    expect(screen.getByText(text("proposal.cancelled_toast"))).toBeInTheDocument();
    expect(document.getElementById("main")).toHaveFocus();
    const sent = { reason: "Out of stock", content_hash: "v1:abc", state };
    expect(bodies(calls, CANCEL)).toEqual([sent, sent]);
  });

  test("keeping the order sends nothing more, from the question or from the code, and keeps the text", async () => {
    const { count } = server("admin", { [READ]: () => json(200, APPROVED), [CANCEL]: () => apiError(403, "step_up_required") });
    const u = await open("/proposals/1042");
    const opener = await screen.findByRole("button", { name: text("proposal.cancel") });
    await u.click(opener);
    await u.type(reason(), "Late");
    await u.click(button("proposal.cancel_keep"));
    expect(opener).toHaveFocus();
    expect(count(CANCEL)).toBe(0);
    await u.click(opener);
    expect(reason()).toHaveValue("Late");
    await u.click(submit());
    await screen.findByLabelText(new RegExp(`^${text("mfa.code")}`));
    await u.click(button("proposal.cancel_keep"));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(count(CANCEL)).toBe(1);
  });

  test("placed meanwhile: nothing is cancelled until the person saw that and decides again", async () => {
    const { calls, count } = server("buyer", { [READ]: [() => json(200, APPROVED), () => json(200, ordered)], [CANCEL]: [() => apiError(409, "proposal_changed"), () => apiError(409, "proposal_busy", "Try again in a moment.")] });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.cancel") }));
    await u.type(reason(), "Late");
    await u.click(submit());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(text("err.proposal_changed_cancel"));
    expect(alert).toHaveTextContent("Error code: proposal_changed");
    expect(alert).toHaveFocus();
    expect([count(CANCEL), count(READ)]).toEqual([1, 1]);
    await u.click(button("proposal.reload"));
    expect(await screen.findByText(text("proposal.state.ordered"), { selector: ".badge" })).toBeInTheDocument();
    await u.click(button("proposal.cancel"));
    expect(reason()).toHaveValue("Late");
    expect(dialog()).toHaveTextContent(text("proposal.cancel_ordered_body"));
    await u.click(submit());
    expect(await screen.findByText("Try again in a moment.")).toBeInTheDocument();
    expect(bodies(calls, CANCEL).at(-1)).toEqual({ reason: "Late", content_hash: "v1:abc", state: "ordered" });
    expect(count(READ)).toBe(2); // busy: the page stays, to try again
  });

  test("a code that is accepted after the person kept the order cancels nothing", async () => {
    let accept = (): void => undefined;
    const waiting = new Promise<Response>((resolve) => {
      accept = () => {
        resolve(json(200, { verified_at: "2026-12-28T14:00:00Z" }));
      };
    });
    const { count } = server("buyer", { [READ]: () => json(200, APPROVED), [CANCEL]: () => apiError(403, "step_up_required"), "POST /api/auth/mfa/step-up/": () => waiting });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.cancel") }));
    await u.type(reason(), "Late");
    await u.click(submit());
    await u.type(await screen.findByLabelText(new RegExp(`^${text("mfa.code")}`)), "123456");
    await u.click(button("stepup.submit"));
    await u.click(button("proposal.cancel_keep"));
    await act(async () => {
      accept();
      await waiting;
    });
    expect(count(CANCEL)).toBe(1);
    expect(screen.queryByText(text("proposal.cancelled_toast"))).toBeNull();
  });

  test("placed while the person typed the code: it is not sent a third time", async () => {
    const { count } = server("buyer", { [READ]: () => json(200, APPROVED), [CANCEL]: [() => apiError(403, "step_up_required"), () => apiError(409, "proposal_changed")] });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.cancel") }));
    await u.type(reason(), "Late");
    await u.click(submit());
    await u.type(await screen.findByLabelText(new RegExp(`^${text("mfa.code")}`)), "123456");
    await u.click(button("stepup.submit"));
    expect(await screen.findByRole("alert")).toHaveTextContent(text("err.proposal_changed_cancel"));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(count(CANCEL)).toBe(2);
  });

  test("cancelled by a colleague meanwhile: the API's words, and the page shows who and why", async () => {
    server("buyer", { [READ]: [() => json(200, APPROVED), () => json(200, cancelledFrom("approved", "Duplicate"))], [CANCEL]: () => apiError(409, "proposal_not_approved", "This order is not approved.") });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.cancel") }));
    await u.type(reason(), "Late");
    await u.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent("This order is not approved.");
    expect(await screen.findByText("Duplicate")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text("proposal.cancel") })).toBeNull();
  });

  test("another role gets no button", async () => {
    server("approver", { [READ]: () => json(200, { ...APPROVED, cancel_refusal: "role" }) });
    await open("/proposals/1042");
    expect(within(await card()).queryByRole("button")).toBeNull();
  });

  test("offline it does nothing", async () => {
    server("buyer", { [READ]: () => json(200, APPROVED) });
    const u = await open("/proposals/1042");
    const opener = await screen.findByRole("button", { name: text("proposal.cancel") });
    act(() => {
      setOnline(false);
    });
    expect(opener).toHaveAttribute("aria-disabled", "true");
    await u.click(opener);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("print an approved order and mark it as ordered", () => {
  const submit = (): HTMLElement => within(dialog()).getByRole("button", { name: text("proposal.place") });
  const names = async (): Promise<(string | null)[]> =>
    within(await card())
      .queryAllByRole("button")
      .map((each) => (each.lastChild as Text).textContent);

  test("a buyer marks it with its reference: no code, what was on the screen, and then the record", async () => {
    const { calls, count } = server("buyer", { [READ]: [() => json(200, TO_PLACE), () => json(200, placedAs("CTD-11824"))], [PLACE]: () => json(200, {}) });
    const u = await open("/proposals/1042");
    await screen.findByRole("button", { name: text("proposal.place") });
    expect(await names()).toEqual([text("proposal.place"), text("proposal.download_pdf"), text("proposal.cancel")]);
    await u.click(button("proposal.place"));
    expect(reason()).toHaveFocus();
    expect(dialog()).toHaveAccessibleDescription(`${text("proposal.place_note")} ${text("proposal.place_final")}`);
    expect(within(dialog()).queryByRole("button", { name: text("common.cancel") })).toBeNull();
    await u.click(submit());
    expect(dialog()).toHaveTextContent(text("val.required"));
    fireEvent.change(reason(), { target: { value: "x".repeat(101) } });
    await u.click(submit());
    expect(dialog()).toHaveTextContent("100");
    expect(count(PLACE)).toBe(0);
    fireEvent.change(reason(), { target: { value: " CTD-11824 " } });
    await u.keyboard("{Enter}");

    expect(await screen.findByText("The order was placed with the supplier. Reference: CTD-11824.")).toBeInTheDocument();
    const region = await card();
    expect(region).toHaveTextContent(`Order referenceCTD-11824Marked as ordered by${BUYER.email}Marked as ordered on`);
    expect(await names()).toEqual([text("proposal.download_pdf"), text("proposal.cancel")]);
    expect(screen.getByText(text("proposal.placed_toast"))).toBeInTheDocument();
    expect(document.getElementById("main")).toHaveFocus();
    expect(bodies(calls, PLACE)).toEqual([{ order_reference: "CTD-11824", content_hash: "v1:abc" }]);
  });

  test("not yet: nothing is sent and the reference is kept", async () => {
    const { count } = server("admin", { [READ]: () => json(200, TO_PLACE) });
    const u = await open("/proposals/1042");
    const opener = await screen.findByRole("button", { name: text("proposal.place") });
    await u.click(opener);
    await u.type(reason(), "A-1");
    await u.click(button("proposal.place_later"));
    expect(opener).toHaveFocus();
    await u.click(opener);
    expect(reason()).toHaveValue("A-1");
    expect(count(PLACE)).toBe(0);
  });

  test("a colleague was first: the API's words, and the page shows their reference", async () => {
    server("buyer", { [READ]: [() => json(200, TO_PLACE), () => json(200, placedAs("MC-55018"))], [PLACE]: () => apiError(409, "proposal_already_ordered", "This purchase order is already marked as ordered.") });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.place") }));
    await u.type(reason(), "A-1");
    await u.click(submit());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This purchase order is already marked as ordered.");
    expect(alert).toHaveTextContent("Error code: proposal_already_ordered");
    expect(await screen.findByText("MC-55018")).toBeInTheDocument();
    expect(screen.queryByText(text("proposal.placed_toast"))).toBeNull();
  });

  test("changed meanwhile: it is not sent again until the person saw the current version", async () => {
    const { count } = server("buyer", { [READ]: () => json(200, TO_PLACE), [PLACE]: () => apiError(409, "proposal_changed") });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.place") }));
    await u.type(reason(), "A-1");
    await u.click(submit());
    expect(await screen.findByRole("alert")).toHaveTextContent(text("err.proposal_changed_place"));
    expect([count(PLACE), count(READ)]).toEqual([1, 1]);
    await u.click(button("proposal.reload"));
    await waitFor(() => {
      expect(count(READ)).toBe(2);
    });
    expect(count(PLACE)).toBe(1);
  });

  test("what the API says about the reference is shown on the field", async () => {
    server("buyer", { [READ]: () => json(200, TO_PLACE), [PLACE]: () => json(400, { code: "invalid_request", detail: "Invalid.", errors: { order_reference: [{ code: "invalid", message: "Not a valid string." }] } }) });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.place") }));
    await u.type(reason(), "A-1");
    await u.click(submit());
    expect(await within(dialog()).findByText("Not a valid string.")).toBeInTheDocument();
    expect(reason()).toHaveFocus();
  });

  test.each([
    ["en", "purchase-order-1042.pdf"],
    ["es", "orden-de-compra-1042.pdf"],
  ] as const)("a viewer only downloads it, in the language of the app: %s", async (language, name) => {
    const { calls, count } = server("viewer", { [READ]: () => json(200, { ...TO_PLACE, mark_ordered_refusal: "role", cancel_refusal: "role" }), [PDF]: () => new Response("%PDF") });
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      saved.push(this.download);
    });
    const u = await open("/proposals/1042", language);
    await u.click(await screen.findByRole("button", { name: copy(language, "proposal.download_pdf") }));
    await waitFor(() => {
      expect(saved).toEqual([name]);
    });
    expect(count(PDF)).toBe(1);
    expect(calls.find((call) => call.path.endsWith("/pdf/"))?.headers.get("Accept-Language")).toBe(language);
    expect(within(screen.getByRole("region", { name: copy(language, "proposal.decision_title") })).getAllByRole("button")).toHaveLength(1);
  });

  test("a PDF that fails says why, and the page shows the current state", async () => {
    const inactive = { ...TO_PLACE, mark_ordered_refusal: "proposal_inactive", pdf_refusal: "proposal_inactive" } as const;
    const { count } = server("buyer", { [READ]: [() => json(200, TO_PLACE), () => json(200, inactive)], [PDF]: [() => apiError(503, "order_pdf_unavailable", "The PDF could not be stored or read."), () => apiError(409, "proposal_inactive", "The supplier was deactivated.")] });
    const u = await open("/proposals/1042");
    await u.click(await screen.findByRole("button", { name: text("proposal.download_pdf") }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Error code: order_pdf_unavailable");
    expect(alert).toHaveFocus();
    expect(count(READ)).toBe(1);
    await u.click(button("proposal.download_pdf"));
    expect(await screen.findByText("The supplier was deactivated.")).toBeInTheDocument();
    expect(await screen.findByText(text("proposal.place_inactive"))).toBeInTheDocument();
    expect(await names()).toEqual([text("proposal.cancel")]);
  });

  test("the reference stays after a cancellation, and there is no PDF", async () => {
    const { placement } = placedAs("CTD-11824");
    server("buyer", { [READ]: () => json(200, { ...cancelledFrom("ordered", "Late"), placement }) });
    await open("/proposals/1042");
    expect(await card()).toHaveTextContent("Order referenceCTD-11824");
    expect(await names()).toEqual([]);
  });

  test("offline neither does anything", async () => {
    const { count } = server("buyer", { [READ]: () => json(200, TO_PLACE) });
    const u = await open("/proposals/1042");
    await screen.findByRole("button", { name: text("proposal.place") });
    act(() => {
      setOnline(false);
    });
    await u.click(button("proposal.place"));
    await u.click(button("proposal.download_pdf"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(count(PDF)).toBe(0);
  });
});

describe("an item that was in a cancelled order", () => {
  const line = async (name: string): Promise<HTMLElement> => (await screen.findByRole("heading", { name })).closest("li") as HTMLElement;

  test("its line says so to every role, in the unit of that order, and it is no risk flag", async () => {
    server("viewer", { [READ]: detail({ recent_cancellations: [CANCELLED_BEFORE] }) });
    await open("/proposals/1042");
    const note = within(await line("Aceite de soya")).getByRole("note");
    expect(note).toHaveTextContent("This item was in an order that was cancelled on Dec 22, 2026. Quantity: 23 boxes.");
    expect(note).toHaveTextContent(text("proposal.recent_ordered"));
    expect(note).toHaveTextContent("Reason: Late <b>again</b>"); // as written, never as markup
    expect(within(note).getByRole("link", { name: "Proposal 1035" })).toHaveAttribute("href", "/proposals/1035");
    expect(within(await line("Arroz selecto")).queryByRole("note")).toBeNull();
    expect(await risks()).not.toHaveTextContent("Late");
  });

  test("several orders share one box, in the order of the API, and none is hidden", async () => {
    server("approver", { [READ]: detail({ recent_cancellations: [{ ...CANCELLED_BEFORE, proposal: 1040, cancelled_from: "approved", reason: "Too many" }, CANCELLED_BEFORE] }) });
    await open("/proposals/1042", "es");
    const note = within(await line("Aceite de soya")).getByRole("note");
    expect(note).toHaveTextContent("Este artículo estaba en 2 órdenes que se cancelaron hace poco.");
    const entries = within(note).getAllByRole("listitem");
    expect(entries.map((entry) => within(entry).getByRole("link").getAttribute("href"))).toEqual(["/proposals/1040", "/proposals/1035"]);
    expect(entries.map((entry) => entry.textContent.includes(copy("es", "proposal.recent_ordered")))).toEqual([false, true]);
  });
});

describe("states", () => {
  const NOT_WAITING = { approve_refusal: "proposal_not_waiting", reject_refusal: "proposal_not_waiting" } as const;
  const approval = { id: 1, approved_by: APPROVER, approved_at: "2026-12-28T14:02:00Z", reason: "Needed", justification: "", revision: 1, risk_severity: null, content_hash: "v1:abc", voided_at: null, voided_by: null };
  const rejection = { rejected_by: APPROVER, rejected_at: "2026-12-28T14:02:00Z", reason: "Too much", content_hash: "v1:abc" };

  test.each<[string, Partial<ProposalDetail>, Key, string[]]>([
    ["rejected", { ...NOT_WAITING, state: "rejected", rejection }, "proposal.state.rejected", ["Rejected by", APPROVER.email, "Too much"]],
    ["ordered", { ...NOT_WAITING, state: "ordered", approval }, "proposal.state.ordered", ["Approved by", APPROVER.email, "Needed"]],
    ["expired", { ...NOT_WAITING, state: "expired" }, "proposal.state.expired", ["It expired on Jan 4, 2027 without a decision"]],
    ["overdue, before the job ran", { approve_refusal: "proposal_expired", reject_refusal: "proposal_expired" }, "proposal.state.expired", ["It expired on Jan 4, 2027 without a decision"]],
    ["replaced", { ...NOT_WAITING, state: "cancelled", replaced_by_run: 6, state_changed_at: "2026-12-29T14:00:00Z" }, "proposal.state.cancelled", ["newer proposals were generated on Dec 29, 2026"]],
    ["edited after its approval", { approval: { ...approval, voided_at: "2026-12-28T15:00:00Z", voided_by: APPROVER } }, "proposal.state.proposed", ["An earlier approval no longer counts", `${APPROVER.email} approved this proposal on Dec 28, 2026`]],
  ])("%s", async (_name, change, pill, shown) => {
    server("approver", { [READ]: detail(change) });
    await open("/proposals/1042");
    const region = await card();
    expect(screen.getByText(text(pill), { selector: ".badge" })).toBeInTheDocument();
    shown.forEach((part) => {
      expect(document.getElementById("main")).toHaveTextContent(part);
    });
    expect(within(region).queryAllByRole("button")).toHaveLength(change.approve_refusal === undefined ? 2 : 0);
    // A void approval is not the decision of the order.
    expect(within(region).queryByText("Approved by") !== null).toBe(change.state === "ordered");
  });

  test("cancelled, but not by newer proposals: it does not say so", async () => {
    server("approver", { [READ]: detail({ ...NOT_WAITING, state: "cancelled", state_changed_at: "2026-12-29T14:00:00Z" }) });
    await open("/proposals/1042");
    await card();
    expect(document.getElementById("main")).not.toHaveTextContent("newer proposals");
  });

  test("a viewer reads who made and rejected it", async () => {
    server("viewer", { [READ]: detail({ ...NOT_WAITING, state: "rejected", rejection }) });
    await open("/proposals/1042");
    const region = await card();
    expect(region).toHaveTextContent(DETAIL.created_by.email);
    expect(region).toHaveTextContent(`Rejected by${APPROVER.email}`);
    expect(within(region).queryByRole("button")).toBeNull();
  });
});
