// Endpoint functions for purchase order proposals (S5-09). Thin and typed; no state.

import { apiDownload, apiRequest } from "./client";
import { allPages, MAX_PAGE_SIZE, withQuery, type QueryOf } from "./query";
import type { paths } from "./schema";
import type { ApproveRequest, CancelRequest, EditRequest, ItemPlan, MarkOrderedRequest, Page, Proposal, ProposalDetail, ProposalLine, ProposalRun, RejectRequest, RiskCheck } from "./types";

const RUNS = "/api/proposal-runs/" satisfies keyof paths;
const PROPOSALS = "/api/proposals/" satisfies keyof paths;
const LINES = "/api/proposal-lines/" satisfies keyof paths;
const PLANS = "/api/item-plans/" satisfies keyof paths;
const CHECKS = "/api/risk-checks/" satisfies keyof paths;

export type ProposalQuery = QueryOf<typeof PROPOSALS>;
export type ItemPlanQuery = QueryOf<typeof PLANS>;

/** The newest generation, or null when there is none. */
export async function newestProposalRun(signal?: AbortSignal): Promise<ProposalRun | null> {
  const page = await apiRequest<Page<ProposalRun>>(withQuery(RUNS, { page_size: 1 }), { signal });
  return page.results[0] ?? null;
}

/** Propose what to order from the latest forecast. The earlier proposals that wait are cancelled. */
export function generateProposals(): Promise<ProposalRun> {
  return apiRequest(RUNS, { method: "POST" });
}

export function listProposals(query: ProposalQuery, signal?: AbortSignal): Promise<Page<Proposal>> {
  return apiRequest(withQuery(PROPOSALS, query), { signal });
}

export function listItemPlans(query: ItemPlanQuery, signal?: AbortSignal): Promise<Page<ItemPlan>> {
  return apiRequest(withQuery(PLANS, query), { signal });
}

/** A proposal with all its lines and risk checks, every one of the same revision. */
export interface ProposalContents {
  proposal: ProposalDetail;
  lines: ProposalLine[];
  checks: RiskCheck[];
}

const ATTEMPTS = 3;

/**
 * What a person decides on. The hash of the contents is read first, so it can only be older than
 * the lines, and then their revision differs: everything is read again. After a few tries it fails.
 * A decision never names a hash whose contents were not shown.
 */
export async function readProposal(id: number, signal?: AbortSignal): Promise<ProposalContents> {
  for (let attempt = 1; attempt <= ATTEMPTS; attempt += 1) {
    const proposal = await apiRequest<ProposalDetail>(`${PROPOSALS}${String(id)}/`, { signal });
    const ofProposal = { proposal: id, page_size: MAX_PAGE_SIZE };
    const [lines, checks] = await Promise.all([
      allPages<ProposalLine>((page) => apiRequest(withQuery(LINES, { ...ofProposal, page }), { signal })),
      allPages<RiskCheck>((page) => apiRequest(withQuery(CHECKS, { ...ofProposal, page }), { signal })),
    ]);
    const { revision } = proposal;
    if (lines.length === proposal.line_count && lines.every((line) => line.proposal_revision === revision) && checks.every((check) => check.revision === revision)) {
      return { proposal, lines, checks };
    }
  }
  throw new Error(`Proposal ${String(id)} kept changing while it was read (${String(ATTEMPTS)} attempts)`);
}

export function approveProposal(id: number, body: ApproveRequest): Promise<ProposalDetail> {
  return apiRequest(`${PROPOSALS}${String(id)}/approve/`, { method: "POST", body });
}

export function rejectProposal(id: number, body: RejectRequest): Promise<ProposalDetail> {
  return apiRequest(`${PROPOSALS}${String(id)}/reject/`, { method: "POST", body });
}

/** Cancel an approved or ordered order, for good. */
export function cancelProposal(id: number, body: CancelRequest): Promise<ProposalDetail> {
  return apiRequest(`${PROPOSALS}${String(id)}/cancel/`, { method: "POST", body });
}

/** Change quantities and remove lines before a decision. Names only what changes. */
export function editProposal(id: number, body: EditRequest): Promise<ProposalDetail> {
  return apiRequest(`${PROPOSALS}${String(id)}/edit/`, { method: "POST", body });
}

/** Record that a person placed the approved order with the supplier. Nothing is sent to the supplier. */
export function markOrdered(id: number, body: MarkOrderedRequest): Promise<ProposalDetail> {
  return apiRequest(`${PROPOSALS}${String(id)}/mark-ordered/`, { method: "POST", body });
}

/** The approved or ordered order as a PDF, in the language of the app. */
export function downloadOrderPdf(id: number): Promise<Blob> {
  return apiDownload(`${PROPOSALS}${String(id)}/pdf/`);
}
