// Endpoint functions for /api/auth/ (S2-01, S2-02). Thin and typed; no state.

import { apiRequest, endSessionLocally, withSessionLostSuppressed } from "./client";
import { ApiError, isApiError } from "./errors";
import { setAccessToken } from "./tokenStore";
import { announce } from "./crossTab";
import type {
  CurrentUser,
  MfaChallengeBody,
  MfaVerifyRequest,
  PasswordChangeRequest,
  PasswordResetConfirmRequest,
  TokenResponse,
} from "./types";

export type LoginOutcome =
  | { kind: "signed_in"; user: CurrentUser }
  | { kind: "mfa_required"; challenge: string; expiresIn: number }
  | { kind: "mfa_enrollment_required"; challenge: string; expiresIn: number; detail: string };

function storeToken(response: TokenResponse, signal: "signed_in" | "refreshed"): void {
  setAccessToken(response.access_token, response.expires_in);
  announce({ kind: signal }); // a signal only: other tabs check for themselves, no token is shared
}

function challengeOf(error: ApiError): MfaChallengeBody | null {
  const challenge = error.body["challenge"];
  const expires = error.body["expires_in"];
  if (typeof challenge === "string" && challenge !== "" && typeof expires === "number") {
    return { challenge, expires_in: expires };
  }
  return null;
}

export async function fetchMe(): Promise<CurrentUser> {
  return apiRequest<CurrentUser>("/api/auth/me/");
}

export async function login(email: string, password: string): Promise<LoginOutcome> {
  try {
    const response = await apiRequest<TokenResponse>("/api/auth/login/", {
      method: "POST",
      auth: false,
      body: { email, password },
    });
    return finishSignIn(response);
  } catch (error) {
    if (isApiError(error) && error.status === 401) {
      const challenge = challengeOf(error);
      if (challenge !== null && error.code === "mfa_required") {
        return { kind: "mfa_required", challenge: challenge.challenge, expiresIn: challenge.expires_in };
      }
      if (challenge !== null && error.code === "mfa_enrollment_required") {
        return {
          kind: "mfa_enrollment_required",
          challenge: challenge.challenge,
          expiresIn: challenge.expires_in,
          detail: error.detail,
        };
      }
    }
    throw error;
  }
}

export async function verifyMfa(challenge: string, rawCode: string): Promise<LoginOutcome> {
  // S2-02 review: the server rejects a code with surrounding whitespace without counting it,
  // so the client trims. Nothing else is repaired.
  const body: MfaVerifyRequest = { challenge, code: rawCode.trim() };
  const response = await apiRequest<TokenResponse>("/api/auth/mfa/verify/", {
    method: "POST",
    auth: false,
    body,
  });
  return finishSignIn(response);
}

function finishSignIn(response: TokenResponse): LoginOutcome {
  if (response.user === undefined) {
    throw new ApiError({ status: 200, code: "unexpected_response", detail: "" });
  }
  storeToken(response, "signed_in");
  return { kind: "signed_in", user: response.user };
}

/** Revoke this login. Refreshes first when the access token expired (S2-01 F9, done by apiRequest). */
export async function logoutRequest(): Promise<"revoked" | "already_ended"> {
  try {
    await withSessionLostSuppressed(() =>
      apiRequest<{ status: string }>("/api/auth/token/logout/", { method: "POST", body: {} }),
    );
    return "revoked";
  } catch (error) {
    if (isApiError(error) && error.status === 401) {
      return "already_ended"; // the session was already dead on the server
    }
    throw error;
  } finally {
    endSessionLocally("logout");
  }
}

export async function changePassword(request: PasswordChangeRequest): Promise<void> {
  const response = await apiRequest<TokenResponse>("/api/auth/password/change/", {
    method: "POST",
    body: request,
  });
  storeToken(response, "refreshed"); // the server ended every other session and issued this one
}

export async function requestPasswordReset(email: string): Promise<void> {
  await apiRequest<{ status: string }>("/api/auth/password/reset/", {
    method: "POST",
    auth: false,
    body: { email },
  });
}

export async function confirmPasswordReset(request: PasswordResetConfirmRequest): Promise<void> {
  await apiRequest<{ status: string }>("/api/auth/password/reset/confirm/", {
    method: "POST",
    auth: false,
    body: request,
  });
}
