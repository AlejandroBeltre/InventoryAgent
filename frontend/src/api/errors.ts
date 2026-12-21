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

/** Codes of a 401 on an authenticated call or on refresh that mean the session cannot continue. */
export const SESSION_ENDING_CODES: ReadonlySet<string> = new Set([
  "token_expired",
  "token_invalid",
  "token_revoked",
  "token_reuse_detected",
  "refresh_token_missing",
  "mfa_required_relogin",
  "not_authenticated",
]);

export function parseRetryAfter(header: string | null, body: Record<string, unknown>): number | null {
  const fromBody = body["retry_after"];
  if (typeof fromBody === "number" && Number.isFinite(fromBody) && fromBody >= 0) {
    return Math.ceil(fromBody);
  }
  if (header !== null) {
    const seconds = Number(header);
    if (Number.isFinite(seconds) && seconds >= 0) {
      return Math.ceil(seconds);
    }
  }
  return null;
}
