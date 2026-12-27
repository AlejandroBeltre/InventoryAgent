// Endpoint functions for /api/members/ (S2-30, S2-26). Administrators only; the server enforces.
// An issued link is a credential: it passes through to the dialog that shows it and is never kept here.

import { withQuery, type QueryOf } from "./catalog";
import { apiRequest } from "./client";
import { ApiError } from "./errors";
import type { paths } from "./schema";
import type { IssuedLink, Member, Page } from "./types";

export type MemberQuery = QueryOf<"/api/members/">;
export type MemberOrdering = NonNullable<MemberQuery["ordering"]>[number];

/** The administrator waits in a dialog that cannot be closed meanwhile, so the wait has an end. */
export const ACTION_TIMEOUT_MS = 30_000;

const MEMBERS = "/api/members/" satisfies keyof paths;

export function listMembers(query: MemberQuery, signal?: AbortSignal): Promise<Page<Member>> {
  return apiRequest(withQuery(MEMBERS, query), { signal });
}

async function memberAction(membershipId: number, action: "enrolment-link" | "reset", password: string): Promise<IssuedLink> {
  const link = await apiRequest<Partial<IssuedLink> | null>(`${MEMBERS}${membershipId}/mfa/${action}/`, {
    method: "POST",
    body: { password },
    signal: AbortSignal.timeout(ACTION_TIMEOUT_MS),
  });
  if (typeof link?.enrolment_url !== "string" || typeof link.expires_at !== "string" || Number.isNaN(Date.parse(link.expires_at))) {
    throw new ApiError({ status: 200, code: "unexpected_response", detail: "" });
  }
  return { status: "issued", enrolment_url: link.enrolment_url, expires_at: link.expires_at };
}

export function issueEnrolmentLink(membershipId: number, password: string): Promise<IssuedLink> {
  return memberAction(membershipId, "enrolment-link", password);
}

export function resetMemberMfa(membershipId: number, password: string): Promise<IssuedLink> {
  return memberAction(membershipId, "reset", password);
}
