// Hand-written request and response types that mirror backend/accounts (S2-01, S2-02).
// A later task may generate these from the OpenAPI schema; until then they are the contract
// this client codes against. Do not change a shape here without a matching backend change.

export type Role = "admin" | "buyer" | "approver" | "viewer";

export type DenialReason =
  | "no_membership"
  | "membership_inactive"
  | "tenant_inactive"
  | "user_inactive";

export type Locale = "en" | "es";

export interface TenantSummary {
  id: string | number;
  name: string;
  slug: string;
}

/** GET /api/auth/me/ and the `user` member of a login response (accounts.views.describe_user). */
export interface CurrentUser {
  id: string | number;
  email: string;
  locale: Locale;
  state: "active" | "no_active_tenant";
  denial_reason: DenialReason | null;
  tenant: TenantSummary | null;
  role: Role | null;
  can_approve_risky: boolean;
}

/** Login, refresh, MFA verify and password change (accounts.views.token_response). */
export interface TokenResponse {
  token_type: "Bearer";
  access_token: string;
  expires_in: number;
  user?: CurrentUser;
}

/** Extra members of the 401 body for `mfa_required` and `mfa_enrollment_required`. */
export interface MfaChallengeBody {
  challenge: string;
  expires_in: number;
}

/** One entry of `errors` in a `password_invalid` response. */
export interface PasswordProblem {
  code: string;
  message: string;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface PasswordChangeRequest {
  current_password: string;
  new_password: string;
}

export interface PasswordResetConfirmRequest {
  uid: string;
  token: string;
  new_password: string;
}

export interface MfaVerifyRequest {
  challenge: string;
  code: string;
}
