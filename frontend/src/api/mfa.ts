// Endpoint functions for /api/auth/mfa/ (S2-02, S2-26). Thin and typed; no state.
// The setup key, recovery codes, passwords and link tokens pass through and are never kept here.

import { apiRequest } from "./client";
import { finishSignIn } from "./auth";
import { ApiError } from "./errors";
import type { CurrentUser, MfaPending, MfaEnrolBeginRequest, MfaEnrolConfirmResponse, MfaStatus } from "./types";

const BASE = "/api/auth/mfa";

/** A login that policy stopped has no session: its challenge authorises the enrolment instead. */
export type EnrolmentAuth = { challenge: string } | "session";

function authOptions(auth: EnrolmentAuth): { bearer?: string } {
  return auth === "session" ? {} : { bearer: auth.challenge };
}

export async function fetchMfaStatus(signal?: AbortSignal): Promise<MfaStatus> {
  return apiRequest<MfaStatus>(`${BASE}/status/`, { signal });
}

export async function beginEnrolment(auth: EnrolmentAuth, body: MfaEnrolBeginRequest): Promise<MfaPending> {
  return apiRequest<MfaPending>(`${BASE}/enroll/begin/`, { method: "POST", body, ...authOptions(auth) });
}

export interface EnrolmentDone {
  recoveryCodes: string[];
  /** Present when the enrolment also completed a stopped login. */
  user: CurrentUser | null;
}

export async function confirmEnrolment(auth: EnrolmentAuth, code: string): Promise<EnrolmentDone> {
  const response = await apiRequest<MfaEnrolConfirmResponse>(`${BASE}/enroll/confirm/`, {
    method: "POST",
    body: { code },
    ...authOptions(auth),
  });
  const { recovery_codes: recoveryCodes, access_token, token_type, expires_in, user } = response;
  if (auth === "session") {
    return { recoveryCodes, user: null };
  }
  if (access_token === undefined || token_type === undefined || expires_in === undefined) {
    throw new ApiError({ status: 200, code: "unexpected_response", detail: "" });
  }
  return { recoveryCodes, user: finishSignIn({ access_token, token_type, expires_in, user }) };
}

export async function beginReplacement(password: string): Promise<MfaPending> {
  return apiRequest<MfaPending>(`${BASE}/replace/begin/`, { method: "POST", body: { password } });
}

export async function confirmReplacement(code: string): Promise<string[]> {
  const response = await apiRequest<{ recovery_codes: string[] }>(`${BASE}/replace/confirm/`, { method: "POST", body: { code } });
  return response.recovery_codes;
}

/** Prove a second factor now, with an app code or a recovery code. */
export async function stepUp(rawCode: string): Promise<void> {
  await apiRequest(`${BASE}/step-up/`, { method: "POST", body: { code: rawCode.trim() } });
}

export async function regenerateRecoveryCodes(): Promise<string[]> {
  const response = await apiRequest<{ recovery_codes: string[] }>(`${BASE}/recovery-codes/regenerate/`, { method: "POST", body: {} });
  return response.recovery_codes;
}

export async function disableMfa(): Promise<void> {
  await apiRequest(`${BASE}/disable/`, { method: "POST", body: {} });
}
