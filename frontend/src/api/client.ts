// Typed fetch wrapper for the backend API.
//
// Rules (docs/security/S2-01-review.md and S2-02-review.md hand-offs, CLAUDE.md rules 3 and 7):
// * the access token is read from memory (tokenStore) and sent as `Authorization: Bearer`;
// * the refresh token is an HttpOnly cookie. This module never sees it. It is sent only to
//   POST /api/auth/token/refresh/ (and, because of its cookie path, to logout) with
//   `credentials: "include"` and the required header `X-Auth-Refresh: 1` on refresh;
// * refresh is single-flight: concurrent 401s in one tab share one promise, and tabs
//   share a Web Lock, so the rotating cookie is never replayed (F3);
// * a request is retried once after a successful refresh, never more;
// * nothing here logs. Tokens never reach console, storage or URLs.

import { ApiError, NetworkError, SESSION_ENDING_CODES, isApiError, parseRetryAfter } from "./errors";
import {
  announceSessionEnded,
  announceToken,
  startCrossTab,
  type SessionEndReason,
} from "./crossTab";
import {
  clearAccessSession,
  getAccessSession,
  getAccessToken,
  isAccessExpired,
  setAccessToken,
} from "./tokenStore";
import type { TokenResponse } from "./types";

const env = import.meta.env as Record<string, string | undefined>;
export const API_BASE_URL: string = (env["VITE_API_BASE_URL"] ?? "").replace(/\/+$/, "");

export const REFRESH_PATH = "/api/auth/token/refresh/";
export const REFRESH_HEADER = "X-Auth-Refresh";
const LOCK_NAME = "inventory-token-refresh";

export interface ClientHooks {
  /** Language for Accept-Language. */
  getLanguage: () => string;
  /** Refresh failed for good (or a retried call was still 401): the session is over. */
  onSessionLost: (code: string) => void;
  /** Another tab ended the session. */
  onRemoteSessionEnded: (reason: SessionEndReason, code: string | null) => void;
  /** A data call answered 403 no_active_tenant. */
  onNoActiveTenant: () => void;
  /** true after any answer, false after a network failure. */
  onConnectivity: (online: boolean) => void;
}

const defaultHooks: ClientHooks = {
  getLanguage: () => "es",
  onSessionLost: () => undefined,
  onRemoteSessionEnded: () => undefined,
  onNoActiveTenant: () => undefined,
  onConnectivity: () => undefined,
};

let hooks: ClientHooks = defaultHooks;
let sessionLostSuppressed = 0;
let inflight: Promise<void> | null = null;

/** Wire the client to the app. Returns a function that undoes it (tests, StrictMode). */
export function configureClient(next: ClientHooks): () => void {
  hooks = next;
  const stop = startCrossTab(
    {
      onSessionEnded: (reason, code) => {
        hooks.onRemoteSessionEnded(reason, code);
      },
    },
    () => getAccessSession()?.expiresAt ?? null,
    clearAccessSession,
  );
  return () => {
    stop();
    if (hooks === next) {
      hooks = defaultHooks;
    }
  };
}

function reportSessionLost(code: string): void {
  clearAccessSession();
  announceSessionEnded("lost", code);
  if (sessionLostSuppressed === 0) {
    hooks.onSessionLost(code);
  }
}

/** Run `fn` without the session-expired dialog (logout: an already dead session is fine). */
export async function withSessionLostSuppressed<T>(fn: () => Promise<T>): Promise<T> {
  sessionLostSuppressed += 1;
  try {
    return await fn();
  } finally {
    sessionLostSuppressed -= 1;
  }
}

function url(path: string): string {
  return `${API_BASE_URL}${path}`;
}

async function readBody(response: Response): Promise<Record<string, unknown>> {
  const text = await response.text();
  if (text === "") {
    return {};
  }
  try {
    const parsed: unknown = JSON.parse(text);
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    return { value: parsed };
  } catch {
    return {};
  }
}

function toApiError(response: Response, body: Record<string, unknown>): ApiError {
  const code =
    typeof body["code"] === "string" && body["code"] !== ""
      ? body["code"]
      : response.status >= 500
        ? "server_error"
        : "unexpected_response";
  const detail = typeof body["detail"] === "string" ? body["detail"] : "";
  return new ApiError({
    status: response.status,
    code,
    detail,
    body,
    retryAfter: parseRetryAfter(response.headers.get("Retry-After"), body),
    requestId: response.headers.get("X-Request-ID"),
  });
}

async function fetchNetwork(input: string, init: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    hooks.onConnectivity(false);
    throw new NetworkError({ cause: error });
  }
  hooks.onConnectivity(true);
  return response;
}

// ---- refresh ------------------------------------------------------------------------------

async function withRefreshLock<T>(fn: () => Promise<T>): Promise<T> {
  const locks = typeof navigator === "undefined" ? undefined : navigator.locks;
  if (locks === undefined || typeof locks.request !== "function") {
    return fn(); // fallback: single-flight inside this tab only (documented in the README)
  }
  return locks.request(LOCK_NAME, fn);
}

async function performRefresh(): Promise<void> {
  const response = await fetchNetwork(url(REFRESH_PATH), {
    method: "POST",
    credentials: "include",
    headers: {
      Accept: "application/json",
      "Accept-Language": hooks.getLanguage(),
      [REFRESH_HEADER]: "1",
    },
  });
  const body = await readBody(response);
  if (!response.ok) {
    const error = toApiError(response, body);
    if (response.status === 401) {
      reportSessionLost(error.code);
    }
    throw error;
  }
  const token = body as unknown as Partial<TokenResponse>;
  if (typeof token.access_token !== "string" || typeof token.expires_in !== "number") {
    throw new ApiError({ status: response.status, code: "unexpected_response", detail: "", body });
  }
  const session = setAccessToken(token.access_token, token.expires_in);
  announceToken(session.token, session.expiresAt);
}

/**
 * Get a fresh access token. `staleToken` is the token the caller just saw fail (or null).
 * Concurrent callers in this tab share one promise; other tabs are held back by the Web Lock
 * and, once they get it, reuse the token that the first tab already stored and broadcast.
 */
export function refreshAccessToken(staleToken: string | null): Promise<void> {
  if (inflight !== null) {
    return inflight;
  }
  const run = withRefreshLock(async () => {
    const current = getAccessSession();
    if (current !== null && current.token !== staleToken && !isAccessExpired()) {
      return; // someone (this tab earlier, or another tab) already refreshed
    }
    await performRefresh();
  }).finally(() => {
    if (inflight === run) {
      inflight = null;
    }
  });
  inflight = run;
  return run;
}

// ---- requests -----------------------------------------------------------------------------

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  /** Send the access token and refresh once on 401. Default true. Login and reset set false. */
  auth?: boolean;
  signal?: AbortSignal;
}

function buildInit(options: RequestOptions, token: string | null): RequestInit {
  const headers: Record<string, string> = {
    Accept: "application/json",
    "Accept-Language": hooks.getLanguage(),
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (token !== null) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  const init: RequestInit = { method: options.method ?? "GET", headers };
  if (options.body !== undefined) {
    init.body = JSON.stringify(options.body);
  }
  if (options.signal !== undefined) {
    init.signal = options.signal;
  }
  return init;
}

async function finish<T>(response: Response): Promise<T> {
  const body = await readBody(response);
  if (!response.ok) {
    const error = toApiError(response, body);
    if (response.status === 403 && error.code === "no_active_tenant") {
      hooks.onNoActiveTenant();
    }
    throw error;
  }
  return body as T;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const auth = options.auth ?? true;
  if (!auth) {
    return finish<T>(await fetchNetwork(url(path), buildInit(options, null)));
  }
  // F9: an expired (or missing) access token is refreshed BEFORE the call, logout included.
  if (isAccessExpired()) {
    await refreshAccessToken(getAccessToken());
  }
  const usedToken = getAccessToken();
  const first = await fetchNetwork(url(path), buildInit(options, usedToken));
  if (first.status !== 401) {
    return finish<T>(first);
  }
  // The server refused the token (revoked, rotated by another tab, clock skew): refresh and
  // retry exactly once.
  await refreshAccessToken(usedToken);
  const second = await fetchNetwork(url(path), buildInit(options, getAccessToken()));
  if (second.status === 401) {
    const error = toApiError(second, await readBody(second));
    reportSessionLost(SESSION_ENDING_CODES.has(error.code) ? error.code : "token_expired");
    throw error;
  }
  return finish<T>(second);
}

/** True when the error means the session is over (used by callers that must not show it twice). */
export function endsSession(error: unknown): boolean {
  return isApiError(error) && error.status === 401 && SESSION_ENDING_CODES.has(error.code);
}

/** Forget the access token and tell the other tabs (logout path). */
export function endSessionLocally(reason: SessionEndReason): void {
  clearAccessSession();
  announceSessionEnded(reason, null);
}

/** Test seam: forget module state between tests. */
export function resetClientForTests(): void {
  inflight = null;
  sessionLostSuppressed = 0;
  hooks = defaultHooks;
  clearAccessSession();
}
