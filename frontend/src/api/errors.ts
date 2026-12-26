/** An HTTP error answer. Every backend error body is {"code", "detail", optional extras}. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  readonly body: Record<string, unknown>;
  readonly retryAfter: number | null;
  readonly requestId: string | null;

  constructor(init: {
    status: number;
    code: string;
    detail: string;
    body?: Record<string, unknown>;
    retryAfter?: number | null;
    requestId?: string | null;
  }) {
    super(`${init.status} ${init.code}`);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.detail = init.detail;
    this.body = init.body ?? {};
    this.retryAfter = init.retryAfter ?? null;
    this.requestId = init.requestId ?? null;
  }
}

/** The request never got an answer (offline, DNS, refused, aborted by the network). */
export class NetworkError extends Error {
  readonly code = "network_error";

  constructor(options?: { cause?: unknown }) {
    super("network_error", options);
    this.name = "NetworkError";
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

export function isNetworkError(value: unknown): value is NetworkError {
  return value instanceof NetworkError;
}

/** Client-side code: the refresh cookie belongs to another user now, the app is reloading (S2-07 review F7). */
export const IDENTITY_CHANGED = "identity_changed";

/** Codes of a 401 on an authenticated call or on refresh that mean the session cannot continue. */
export const SESSION_ENDING_CODES: ReadonlySet<string> = new Set([
  "token_expired",
  "token_invalid",
  "token_revoked",
  "token_reuse_detected",
  "refresh_token_missing",
  "mfa_required_relogin",
  "not_authenticated",
  IDENTITY_CHANGED,
]);

/** The longest wait the UI will show or honour for Retry-After (S2-07 review F6). */
export const MAX_RETRY_AFTER_SECONDS = 3600;

function clampWait(seconds: unknown): number | null {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
    return null; // NaN, infinite, negative: not a usable wait
  }
  return Math.min(MAX_RETRY_AFTER_SECONDS, Math.ceil(seconds));
}

export function parseRetryAfter(header: string | null, body: Record<string, unknown>): number | null {
  const fromBody = clampWait(body["retry_after"]);
  if (fromBody !== null) {
    return fromBody;
  }
  if (header !== null && header.trim() !== "") {
    return clampWait(Number(header));
  }
  return null;
}
