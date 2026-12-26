// Typed fetch wrapper for the backend API.
//
// Rules (docs/security/S2-01-review.md and S2-02-review.md hand-offs, CLAUDE.md rules 3 and 7):
// * the access token is read from memory (tokenStore) and sent as `Authorization: Bearer`;
// * the refresh token is an HttpOnly cookie. This module never sees it. It is sent only to
//   POST /api/auth/token/refresh/ (and, because of its cookie path, to logout) with
//   `credentials: "include"` and the required header `X-Auth-Refresh: 1` on refresh;
// * refresh is single-flight: concurrent 401s in one tab share one promise, and tabs
//   share a Web Lock, so the rotating cookie is never replayed (F3);
// * a refresh that returns another user than the one on screen is discarded, so no request ever
//   goes out under a different name than the page shows (F7);
// * a request is retried once after a successful refresh, never more;
// * nothing here logs. Tokens never reach console, storage or URLs.

import { ApiError, IDENTITY_CHANGED, NetworkError, SESSION_ENDING_CODES, isApiError, parseRetryAfter } from "./errors";
import { announce, startCrossTab, type CrossTabSignal, type SessionEndReason } from "./crossTab";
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
  /** Another tab sent a signal (hint only: the tab must check for itself, never adopt anything). */
  onRemoteSignal: (signal: CrossTabSignal) => void;
  /** This tab completed a refresh: reload the user (role, tenant) the page shows. */
  onRefreshed: () => void;
  /** Id of the user this tab shows, or null when it shows nobody. A refresh must return the same one. */
  shownUserId: () => number | null;
  /** The cookie now belongs to someone else (S2-07 review F7). No token was kept: reload the app. */
  onIdentityChanged: () => void;
  /** A data call answered 403 no_active_tenant. */
  onNoActiveTenant: () => void;
  /** true after any answer, false after a network failure. */
  onConnectivity: (online: boolean) => void;
}

const defaultHooks: ClientHooks = {
  getLanguage: () => "es",
  onSessionLost: () => undefined,
  onRemoteSignal: () => undefined,
  onRefreshed: () => undefined,
  shownUserId: () => null,
  onIdentityChanged: () => undefined,
  onNoActiveTenant: () => undefined,
  onConnectivity: () => undefined,
};

let hooks: ClientHooks = defaultHooks;
let quietDepth = 0;
/** Bumped whenever this tab ends its session, so a refresh that was already in flight cannot put a token back (F4). */
let generation = 0;
/** A refresh that does not answer in this time is abandoned so it cannot hold the cross-tab lock (F3). */
export const REFRESH_TIMEOUT_MS = 15_000;
let inflight: Promise<void> | null = null;

/** Wire the client to the app. Returns a function that undoes it (tests, StrictMode). */
export function configureClient(next: ClientHooks): () => void {
  hooks = next;
  const stop = startCrossTab((signal) => {
    hooks.onRemoteSignal(signal);
  });
  return () => {
    stop();
    if (hooks === next) {
      hooks = defaultHooks;
    }
  };
}

function reportSessionLost(code: string): void {
  generation += 1;
  clearAccessSession();
  if (quietDepth === 0) {
    announce({ kind: "session_ended", reason: "lost" });
    hooks.onSessionLost(code);
  }
}

/**
 * Run `fn` quietly: a dead session found inside it neither opens the session-expired dialog nor
 * is announced to other tabs. Used for logout (a dead session is fine), the boot refresh of a tab
 * that never held a session (F4), and checks triggered by another tab's signal (no ping-pong).
 */
export async function withSessionLostSuppressed<T>(fn: () => Promise<T>): Promise<T> {
  quietDepth += 1;
  try {
    return await fn();
  } finally {
    quietDepth -= 1;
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

async function fetchNetwork(input: string, init: RequestInit, timeoutMs?: number): Promise<Response> {
  const controller = timeoutMs === undefined ? null : new AbortController();
  let timedOut = false;
  const timer =
    controller === null
      ? null
      : setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs);
  let response: Response;
  try {
    response = await fetch(input, controller === null ? init : { ...init, signal: controller.signal });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError" && !timedOut) {
      throw error; // aborted by the caller
    }
    hooks.onConnectivity(false);
    throw new NetworkError({ cause: error }); // includes our own timeout: the session is kept
  } finally {
    if (timer !== null) {
      clearTimeout(timer);
    }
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
  const startedIn = generation;
  const response = await fetchNetwork(
    url(REFRESH_PATH),
    {
      method: "POST",
      credentials: "include",
      headers: {
        Accept: "application/json",
        "Accept-Language": hooks.getLanguage(),
        [REFRESH_HEADER]: "1",
      },
    },
    REFRESH_TIMEOUT_MS,
  );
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
  if (generation !== startedIn) {
    // The user logged out (or the session ended) while this refresh was on the wire: do not put a token back.
    throw new ApiError({ status: 401, code: "token_expired", detail: "", body });
  }
  // F7: check who the new token acts for BEFORE storing it and before any waiting request goes on.
  // Another tab may have signed in as someone else, and a save must never run under that name.
  const shown = hooks.shownUserId();
  if (shown !== null) {
    const owner = token.user?.id;
    if (owner === undefined) {
      throw new ApiError({ status: response.status, code: "unexpected_response", detail: "", body });
    }
    if (owner !== shown) {
      generation += 1;
      clearAccessSession();
      hooks.onIdentityChanged();
      throw new ApiError({ status: 401, code: IDENTITY_CHANGED, detail: "" });
    }
  }
  setAccessToken(token.access_token, token.expires_in);
  announce({ kind: "refreshed" });
  if (quietDepth === 0) {
    hooks.onRefreshed();
  }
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
  generation += 1;
  clearAccessSession();
  announce({ kind: "session_ended", reason });
}

/** Test seam: forget module state between tests. */
export function resetClientForTests(): void {
  inflight = null;
  quietDepth = 0;
  generation = 0;
  hooks = defaultHooks;
  clearAccessSession();
}
