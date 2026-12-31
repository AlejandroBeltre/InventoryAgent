import { expect, test, type Page, type Request } from "@playwright/test";

import type { CurrentUser, ProposalDetail } from "../src/api/types";
import { APPROVED, APPROVER, BUYER, CANCELLED_BEFORE, cancelledFrom, CHECKS, DETAIL, EDITED, EDITED_RICE, LINE_FORECAST, OIL_LINE, placedAs, PROPOSAL, PROPOSAL_RUN, RICE_LINE, TO_PLACE } from "../src/proposals/proposalFixtures";

const NOW = "2026-12-28T14:00:00Z";
const CODE = "123456";

const ME: CurrentUser = { ...APPROVER, locale: "en", state: "active", denial_reason: null, tenant: { id: 1, name: "Distribuidora Costa Norte", slug: "costa-norte", currency_code: "DOP" }, role: "approver", can_approve_risky: false };

/** Answers like the API, and remembers: no decision without a fresh code, and then only one. */
class FakeApi {
  readonly approvals: unknown[] = [];
  readonly cancellations: unknown[] = [];
  readonly edits: unknown[] = [];
  readonly placements: unknown[] = [];
  private fresh = false;

  constructor(
    private proposal: ProposalDetail = DETAIL,
    private readonly me: CurrentUser = ME,
  ) {}

  async install(page: Page): Promise<void> {
    await page.route("**/api/**", (route) => {
      if (new URL(route.request().url()).pathname === "/api/proposals/1042/pdf/") {
        return route.fulfill({ status: 200, contentType: "application/pdf", body: "%PDF-1.7" });
      }
      const { status, body } = this.answer(route.request());
      return route.fulfill({ status, json: body });
    });
  }

  private answer(request: Request): { status: number; body: unknown } {
    const { pathname, searchParams } = new URL(request.url());
    const ok = (body: unknown): { status: number; body: unknown } => ({ status: 200, body });
    const page = (results: unknown[]): { status: number; body: unknown } => ok({ count: results.length, next: null, previous: null, results });
    switch (`${request.method()} ${pathname}`) {
      case "POST /api/auth/token/refresh/":
        return ok({ token_type: "Bearer", access_token: "access", expires_in: 600, user: this.me });
      case "GET /api/auth/me/":
        return ok(this.me);
      case "GET /api/auth/mfa/status/":
        return ok({ enabled: true, enrolment_pending: false, required: true, required_reason: "approver_role", recovery_codes_remaining: 8, step_up: { fresh: this.fresh, max_age_minutes: 5 } });
      case "POST /api/auth/mfa/step-up/":
        if ((request.postDataJSON() as { code: string }).code !== CODE) {
          return { status: 400, body: { code: "invalid_mfa_code", detail: "The code is not valid." } };
        }
        this.fresh = true;
        return ok({ verified_at: NOW });
      case "GET /api/proposal-runs/":
        return page([PROPOSAL_RUN]);
      case "GET /api/proposals/":
        return page((searchParams.get("waiting") === "true") === (this.proposal.state === "proposed") ? [{ ...PROPOSAL, state: this.proposal.state, state_changed_at: this.proposal.state_changed_at }] : []);
      case "GET /api/proposals/1042/":
        return ok(this.proposal);
      case "GET /api/proposal-lines/":
        return page(this.proposal.revision === 2 ? [EDITED_RICE] : [RICE_LINE, OIL_LINE]);
      case "GET /api/risk-checks/":
        return page(CHECKS.filter((check) => this.proposal.revision === 1 || check.line !== OIL_LINE.id).map((check) => ({ ...check, revision: this.proposal.revision })));
      case "POST /api/proposals/1042/edit/":
        this.edits.push(request.postDataJSON());
        this.proposal = { ...EDITED, approve_refusal: "creator", reject_refusal: "creator", edit_refusal: null };
        return ok(this.proposal);
      case "GET /api/forecasts/81/":
        return ok(LINE_FORECAST);
      case "POST /api/proposals/1042/approve/": {
        if (!this.fresh) {
          return { status: 403, body: { code: "step_up_required", detail: "Confirm it is you.", max_age_minutes: 5 } };
        }
        const body = request.postDataJSON() as { reason: string; content_hash: string; revision: number };
        this.approvals.push(body);
        this.proposal = {
          ...DETAIL,
          state: "approved",
          state_changed_at: NOW,
          approve_refusal: "proposal_not_waiting",
          reject_refusal: "proposal_not_waiting",
          approval: { id: 1, approved_by: APPROVER, approved_at: NOW, reason: body.reason, justification: "", revision: 1, risk_severity: null, content_hash: body.content_hash, voided_at: null, voided_by: null },
        };
        return ok(this.proposal);
      }
      case "POST /api/proposals/1042/cancel/": {
        if (!this.fresh) {
          return { status: 403, body: { code: "step_up_required", detail: "Confirm it is you.", max_age_minutes: 5 } };
        }
        const body = request.postDataJSON() as { reason: string; state: "approved" | "ordered" };
        this.cancellations.push(body);
        this.proposal = cancelledFrom(body.state, body.reason, NOW);
        return ok(this.proposal);
      }
      case "POST /api/proposals/1042/mark-ordered/": {
        const body = request.postDataJSON() as { order_reference: string };
        this.placements.push(body);
        this.proposal = placedAs(body.order_reference, NOW);
        return ok(this.proposal);
      }
      default:
        return { status: 501, body: { code: "not_in_this_test", detail: `${request.method()} ${pathname}` } };
    }
  }
}

test("an approver reviews a proposal and approves it with a reason and a code", async ({ page }) => {
  const api = new FakeApi();
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  await page.clock.setFixedTime(NOW);
  await api.install(page);

  await page.goto("/proposals");
  await expect(page.getByRole("row", { name: /Molinos del Cibao/ })).toContainText("7 days left");
  await page.getByRole("link", { name: "Review: Molinos del Cibao, Proposal 1042" }).click();

  await expect(page.getByRole("heading", { level: 1, name: "Molinos del Cibao" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Risk checks" })).toContainText("The unit cost of 61.52 is 15% above the typical 53.5.");
  await page.getByRole("button", { name: /^Show reasoning.*Arroz selecto$/ }).click();
  await expect(page.getByText(RICE_LINE.explanation)).toBeVisible();
  await expect(page.getByRole("img", { name: /^Line chart/ })).toBeVisible();

  const decision = page.getByRole("region", { name: "Decision" });
  await decision.getByRole("button", { name: "Approve" }).click();
  const question = page.getByRole("dialog", { name: "Approve this order?" });
  await expect(question.getByRole("textbox")).toBeFocused();
  await question.getByRole("button", { name: "Approve" }).click();
  await expect(question).toContainText("This field is required.");
  await question.getByRole("textbox").fill("Needed for March");
  await question.getByRole("button", { name: "Approve" }).click();

  const proof = page.getByRole("alertdialog");
  await proof.getByRole("textbox").fill("000000");
  await proof.getByRole("button", { name: "Verify and continue" }).click();
  await expect(proof.getByRole("textbox")).toHaveAttribute("aria-invalid", "true");
  expect(api.approvals).toEqual([]);
  await proof.getByRole("textbox").fill(CODE);
  await proof.getByRole("button", { name: "Verify and continue" }).click();

  await expect(page.locator("dialog")).toHaveCount(0);
  await expect(decision).toContainText(APPROVER.email);
  await expect(decision).toContainText("Needed for March");
  await expect(decision.getByRole("button")).toHaveCount(0);
  await expect(page.locator("#main")).toBeFocused();
  expect(api.approvals).toEqual([{ reason: "Needed for March", content_hash: DETAIL.content_hash, revision: 1 }]);

  await page.getByRole("link", { name: "Proposals" }).first().click();
  await expect(page.getByText("Nothing to review")).toBeVisible();
  await page.getByRole("tab", { name: "History" }).click();
  await expect(page.getByRole("row", { name: /Molinos del Cibao/ })).toContainText("Approved");
  expect(problems).toEqual([]);
});

test("a buyer cancels an order that was placed, with a reason and a code", async ({ page }) => {
  const api = new FakeApi({ ...APPROVED, state: "ordered" }, { ...ME, ...BUYER, role: "buyer" });
  await page.clock.setFixedTime(NOW);
  await api.install(page);

  await page.goto("/proposals/1042");
  const decision = page.getByRole("region", { name: "Decision" });
  await decision.getByRole("button", { name: "Cancel order" }).click();
  const question = page.getByRole("dialog", { name: "Cancel this order?" });
  await expect(question).toContainText("This order was already placed with the supplier");
  await question.getByRole("textbox").fill("The supplier is late");
  await page.keyboard.press("Escape");
  await expect(decision.getByRole("button", { name: "Cancel order" })).toBeFocused();
  await decision.getByRole("button", { name: "Cancel order" }).click();
  await question.getByRole("button", { name: "Cancel order" }).click();

  const proof = page.getByRole("alertdialog");
  await expect(proof.getByRole("button", { name: "Keep the order" })).toBeVisible();
  expect(api.cancellations).toEqual([]);
  await proof.getByRole("textbox").fill(CODE);
  await proof.getByRole("button", { name: "Verify and continue" }).click();

  await expect(page.locator("dialog")).toHaveCount(0);
  await expect(page.getByText("Cancelled after approval")).toBeVisible();
  await expect(decision).toContainText("The supplier is late");
  await expect(decision.getByRole("button")).toHaveCount(0);
  expect(api.cancellations).toEqual([{ reason: "The supplier is late", content_hash: DETAIL.content_hash, state: "ordered" }]);
});

for (const width of [1280, 360]) {
  test(`a buyer changes a quantity and removes an item, ${String(width)} pixels wide`, async ({ page }) => {
    const api = new FakeApi({ ...DETAIL, approve_refusal: "creator", reject_refusal: "creator", edit_refusal: null }, { ...ME, ...BUYER, role: "buyer" });
    const fits = async (): Promise<void> => {
      await page.evaluate(() => document.fonts.ready); // until then an icon is as wide as its name
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    };
    await page.setViewportSize({ width, height: 800 });
    await page.clock.setFixedTime(NOW);
    await api.install(page);

    await page.goto("/proposals/1042");
    await page.getByRole("button", { name: "Edit order" }).click();
    const rice = page.getByRole("group", { name: "Arroz selecto" });
    await expect(rice.getByRole("textbox")).toBeFocused();
    await rice.getByRole("textbox").fill("35");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByRole("alert")).toContainText("The nearest quantities are 30 bags and 40 bags.");
    await fits();
    await rice.getByRole("button", { name: "Use 40 bags" }).click();
    await page.getByRole("button", { name: /^Remove.*Aceite de soya$/ }).click();
    const changes = page.getByRole("region", { name: "Your changes" });
    await expect(changes).toContainText("$9,820.00");
    await fits();
    expect(api.edits).toEqual([]);
    await changes.getByRole("button", { name: "Save changes" }).click();

    await expect(page.getByRole("region", { name: "Removed from this order" })).toContainText("Aceite de soya");
    await expect(page.getByText("Quantity changed")).toBeVisible();
    await expect(page.locator("#main")).toBeFocused();
    await expect(page.getByRole("region", { name: "Decision" })).toContainText(BUYER.email);
    await fits();
    expect(api.edits).toEqual([{ content_hash: DETAIL.content_hash, lines: [{ line: RICE_LINE.id, quantity: "40" }], remove: [OIL_LINE.id] }]);
  });
}

test("an approver sees on a phone that an item was in a cancelled order, and nothing overflows", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.clock.setFixedTime(NOW);
  await new FakeApi({ ...DETAIL, recent_cancellations: [{ ...CANCELLED_BEFORE, reason: "x".repeat(1000) }] }).install(page);
  await page.goto("/proposals/1042");
  const note = page.getByRole("note");
  await expect(note).toContainText("it may still arrive");
  await expect(note.getByRole("link", { name: "Proposal 1035" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready); // until then an icon is as wide as its name
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("a buyer downloads an approved order on a phone and marks it as ordered", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const api = new FakeApi(TO_PLACE, { ...ME, ...BUYER, role: "buyer" });
  await page.clock.setFixedTime(NOW);
  await api.install(page);
  await page.goto("/proposals/1042");
  const decision = page.getByRole("region", { name: "Decision" });
  const saving = page.waitForEvent("download");
  await decision.getByRole("button", { name: "Download PDF" }).click();
  expect((await saving).suggestedFilename()).toBe("purchase-order-1042.pdf");

  await decision.getByRole("button", { name: "Mark as ordered" }).click();
  const question = page.getByRole("dialog", { name: "Mark this order as ordered?" });
  await expect(question.getByRole("textbox")).toBeFocused();
  const reference = "R".repeat(100);
  await question.getByRole("textbox").fill(reference);
  await page.keyboard.press("Enter");

  await expect(page.locator("dialog")).toHaveCount(0);
  await expect(page.getByText(`Reference: ${reference}.`)).toBeVisible();
  await expect(decision.getByRole("button")).toHaveCount(2);
  expect(api.placements).toEqual([{ order_reference: reference, content_hash: DETAIL.content_hash }]);
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
