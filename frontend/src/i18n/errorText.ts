// Map backend machine codes to the design's copy (docs/design/copy: err.*, val.*).
//
// The backend codes are the source of truth (backend/accounts/*). Where a code has no key in the
// design copy, the server's own message is shown verbatim next to the code and the gap is
// listed in the PR as a copy request; it is never hidden (copy/README.md).

import type { TFunction } from "i18next";

import { ApiError, NetworkError } from "../api/errors";
import type { PasswordProblem } from "../api/types";

/** Django's default MinimumLengthValidator (settings.AUTH_PASSWORD_VALIDATORS has no OPTIONS). */
export const PASSWORD_MIN_LENGTH = 8;

type ErrKey =
  | "err.login_failed"
  | "err.account_locked"
  | "err.rate_limited"
  | "err.token_expired"
  | "err.no_active_tenant"
  | "err.forbidden"
  | "err.not_found"
  | "err.server_error"
  | "err.network_error"
  | "err.validation_error"
  | "err.password_incorrect"
  | "err.reset_token_invalid"
  | "err.invalid_mfa_code"
  | "err.mfa_challenge_expired"
  | "err.mfa_challenge_invalid"
  | "err.mfa_already_enabled"
  | "err.mfa_not_enabled"
  | "err.mfa_no_pending_enrolment"
  | "err.mfa_no_pending_replacement"
  | "err.mfa_required_by_policy"
  | "err.mfa_enrolment_link_required"
  | "err.mfa_enrolment_link_invalid"
  | "err.step_up_required"
  | "err.self_change_refused"
  | "err.member_not_found"
  | "err.member_inactive"
  | "err.conflict"
  | "err.proposal_changed"
  | "mfa.link_required_body";

export const ERROR_KEYS: Readonly<Record<string, ErrKey>> = {
  invalid_credentials: "err.login_failed",
  account_locked: "err.account_locked",
  rate_limited: "err.rate_limited",
  token_expired: "err.token_expired",
  token_invalid: "err.token_expired",
  token_revoked: "err.token_expired",
  token_reuse_detected: "err.token_expired",
  refresh_token_missing: "err.token_expired",
  mfa_required_relogin: "err.token_expired",
  not_authenticated: "err.token_expired",
  identity_changed: "err.token_expired",
  no_active_tenant: "err.no_active_tenant",
  forbidden: "err.forbidden",
  permission_denied: "err.forbidden",
  not_found: "err.not_found",
  server_error: "err.server_error",
  network_error: "err.network_error",
  invalid_request: "err.validation_error",
  current_password_incorrect: "err.password_incorrect",
  invalid_reset_token: "err.reset_token_invalid",
  invalid_mfa_code: "err.invalid_mfa_code",
  // The password was right, but MFA must be set up first and that needs an administrator's link.
  mfa_enrollment_required: "mfa.link_required_body",
  mfa_challenge_expired: "err.mfa_challenge_expired",
  mfa_challenge_invalid: "err.mfa_challenge_invalid",
  mfa_already_enabled: "err.mfa_already_enabled",
  mfa_not_enabled: "err.mfa_not_enabled",
  mfa_no_pending_enrolment: "err.mfa_no_pending_enrolment",
  mfa_no_pending_replacement: "err.mfa_no_pending_replacement",
  mfa_required_by_policy: "err.mfa_required_by_policy",
  mfa_enrolment_link_required: "err.mfa_enrolment_link_required",
  mfa_enrolment_link_invalid: "err.mfa_enrolment_link_invalid",
  step_up_required: "err.step_up_required",
  self_change_refused: "err.self_change_refused",
  member_not_found: "err.member_not_found",
  member_inactive: "err.member_inactive",
  conflict: "err.conflict",
  proposal_changed: "err.proposal_changed",
};

const PASSWORD_PROBLEM_KEYS = {
  password_too_short: "val.password_too_short",
  password_too_common: "val.password_too_common",
  password_entirely_numeric: "val.password_numeric",
  password_too_similar: "val.password_similar",
} as const;

export interface ErrorText {
  /** Human text in the UI language (a design string, or the server message when none exists). */
  text: string;
  /** The machine code, always shown with the text (common.error_code). */
  code: string;
  requestId: string | null;
  /** true when the text came from the design copy, false when it is the server's own message. */
  localised: boolean;
}

function minutesFrom(seconds: number | null): number {
  return Math.max(1, Math.ceil((seconds ?? 60) / 60));
}

export function describeError(
  t: TFunction,
  error: unknown,
  options: { retryAfterSeconds?: number | null } = {},
): ErrorText {
  if (error instanceof NetworkError) {
    return { text: t("err.network_error"), code: "network_error", requestId: null, localised: true };
  }
  if (error instanceof ApiError) {
    let key: ErrKey | undefined = ERROR_KEYS[error.code];
    if (key === undefined && error.status === 404) {
      key = "err.not_found";
    } else if (key === undefined && error.status >= 500) {
      key = "err.server_error";
    }
    if (key === undefined) {
      return { text: error.detail, code: error.code, requestId: error.requestId, localised: false };
    }
    const retry = options.retryAfterSeconds ?? error.retryAfter;
    let text: string;
    if (key === "err.account_locked") {
      text = t(key, { minutes: minutesFrom(retry) });
    } else if (key === "err.rate_limited") {
      text = t(key, { seconds: Math.max(1, retry ?? 1) });
    } else {
      text = t(key);
    }
    return { text, code: error.code, requestId: error.requestId, localised: true };
  }
  // Not an HTTP error: a bug. Say so with a code instead of pretending it was the network.
  return { text: t("err.server_error"), code: "client_error", requestId: null, localised: true };
}

export function passwordProblems(error: unknown): PasswordProblem[] | null {
  if (!(error instanceof ApiError) || error.code !== "password_invalid") {
    return null;
  }
  const list = error.body["errors"];
  if (!Array.isArray(list)) {
    return null;
  }
  return list.filter(
    (item): item is PasswordProblem =>
      typeof item === "object" &&
      item !== null &&
      typeof (item as PasswordProblem).code === "string" &&
      typeof (item as PasswordProblem).message === "string",
  );
}

/** One entry per password rule the server refused: design copy when it exists, else the server text. */
export function passwordProblemText(t: TFunction, problem: PasswordProblem): { text: string; code: string } {
  const key = (PASSWORD_PROBLEM_KEYS as Record<string, string | undefined>)[problem.code];
  if (key === "val.password_too_short") {
    return { text: t("val.password_too_short", { min: PASSWORD_MIN_LENGTH }), code: problem.code };
  }
  if (key === "val.password_too_common") {
    return { text: t("val.password_too_common"), code: problem.code };
  }
  if (key === "val.password_numeric") {
    return { text: t("val.password_numeric"), code: problem.code };
  }
  if (key === "val.password_similar") {
    return { text: t("val.password_similar"), code: problem.code };
  }
  return { text: problem.message, code: problem.code };
}
