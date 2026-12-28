import { expect, test, type Page, type Request } from "@playwright/test";

import type { CurrentUser, ProposalDetail } from "../src/api/types";
import { APPROVER, CHECKS, DETAIL, LINE_FORECAST, OIL_LINE, PROPOSAL, PROPOSAL_RUN, RICE_LINE } from "../src/proposals/proposalFixtures";

const NOW = "2026-12-28T14:00:00Z";
const CODE = "123456";

const ME: CurrentUser = { ...APPROVER, locale: "en", state: "active", denial_reason: null, tenant: { id: 1, name: "Distribuidora Costa Norte", slug: "costa-norte", currency_code: "DOP" }, role: "approver", can_approve_risky: false };

/** Answers like the API, and remembers: no decision without a fresh code, and then only one. */
class FakeApi {
  readonly approvals: unknown[] = [];
  private fresh = false;
  private proposal: ProposalDetail = DETAIL;

  async install(page: Page): Promise<void> {
    await page.route("**/api/**", (route) => {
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
        return ok({ token_type: "Bearer", access_token: "access", expires_in: 600, user: ME });
      case "GET /api/auth/me/":
        return ok(ME);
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
        return page([RICE_LINE, OIL_LINE]);
      case "GET /api/risk-checks/":
        return page(CHECKS);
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
