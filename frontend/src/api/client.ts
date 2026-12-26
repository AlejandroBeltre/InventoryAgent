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
import type { CurrentUser, TokenResponse } from "./types";
import { xhrFetch } from "./xhrFetch";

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
  onIdentityChanged: () => undefined,
  onNoActiveTenant: () => undefined,
  onConnectivity: () => undefined,
};

let hooks: ClientHooks = defaultHooks;
/**
 * Counts the sessions of this tab: raised by every sign-in, logout and loss, never by a refresh.
 * Work that started in one session must not send, store or show anything in the next (S2-08 review).
 */
let epoch = 0;
let signIns = 0;
/** The user this session acts for. Kept while the session-expired dialog waits for the same user. */
let owner: number | null = null;
/** A dead session found by a quiet call. The first ordinary call that meets it reports it. */
let unreportedLoss: string | null = null;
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

function nextEpoch(): void {
  epoch += 1;
  inflight = null; // a refresh of the previous session must not answer for the next one
  unreportedLoss = null;
}

export function sessionEpoch(): number {
  return epoch;
}

/** How many times this tab signed someone in: tells a slow boot that it came too late. */
export function signInCount(): number {
  return signIns;
}

/** The error for work left over from an earlier session. */
export function sessionChanged(): ApiError {
  return new ApiError({ status: 401, code: IDENTITY_CHANGED, detail: "" });
}

/** A completed sign-in: from here on every request acts for `response.user`. */
export function startSession(response: TokenResponse & { user: CurrentUser }): void {
  nextEpoch();
  signIns += 1;
  owner = response.user.id;
  setAccessToken(response.access_token, response.expires_in);
}

function sessionDied(code: string): void {
  nextEpoch();
  clearAccessSession();
  unreportedLoss = code;
}

/**
 * Open the session-expired dialog and tell the other tabs, once per loss. Quiet calls leave that
 * to their caller: logout (a dead session is fine), the boot refresh of a tab that never held a
 * session (F4), and checks triggered by another tab's signal (no ping-pong). Quiet belongs to the
 * call, so a save that runs at the same time is still loud.
 */
function reportLoss(quiet: boolean): void {
  if (!quiet && unreportedLoss !== null) {
    const code = unreportedLoss;
    unreportedLoss = null;
    announce({ kind: "session_ended", reason: "lost" });
    hooks.onSessionLost(code);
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

type Transport = (input: string, init: RequestInit) => Promise<Response>;
const withFetch: Transport = (input, init) => fetch(input, init);

async function fetchNetwork(input: string, init: RequestInit, timeoutMs?: number, transport: Transport = withFetch): Promise<Response> {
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
    response = await transport(input, controller === null ? init : { ...init, signal: controller.signal });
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

async function performRefresh(startedIn: number, quiet: boolean): Promise<void> {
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
  if (epoch !== startedIn) {
    // Logged out, or someone signed in, while this refresh was on the wire: its answer is void.
    throw sessionChanged();
  }
  if (!response.ok) {
    const error = toApiError(response, body);
    if (response.status === 401) {
      sessionDied(error.code);
    }
    throw error;
  }
  const token = body as unknown as Partial<TokenResponse>;
  if (typeof token.access_token !== "string" || typeof token.expires_in !== "number") {
    throw new ApiError({ status: response.status, code: "unexpected_response", detail: "", body });
  }
  // F7: check who the new token acts for BEFORE storing it and before any waiting request goes on.
  // Another tab may have signed in as someone else, and a save must never run under that name.
  const user = token.user?.id;
  if (owner !== null && user === undefined) {
    throw new ApiError({ status: response.status, code: "unexpected_response", detail: "", body });
  }
  if (owner !== null && user !== owner) {
    nextEpoch();
    clearAccessSession();
    hooks.onIdentityChanged();
    throw sessionChanged();
  }
  owner = user ?? null;
  setAccessToken(token.access_token, token.expires_in);
  announce({ kind: "refreshed" });
  if (!quiet) {
    hooks.onRefreshed();
  }
}

/**
 * Get a fresh access token. `staleToken` is the token the caller just saw fail (or null).
 * Concurrent callers in this tab share one promise; other tabs are held back by the Web Lock
 * and, once they get it, reuse the token that the first tab already stored and broadcast.
 */
export async function refreshAccessToken(staleToken: string | null, { quiet = false }: { quiet?: boolean } = {}): Promise<void> {
  try {
    await (inflight ?? startRefresh(staleToken, quiet));
  } catch (error) {
    reportLoss(quiet);
    throw error;
  }
}

function startRefresh(staleToken: string | null, quiet: boolean): Promise<void> {
  const startedIn = epoch;
  const run = withRefreshLock(async () => {
    if (epoch !== startedIn) {
      throw sessionChanged(); // the session changed while this tab waited for the lock
    }
    const current = getAccessSession();
    if (current !== null && current.token !== staleToken && !isAccessExpired()) {
      return; // this tab already refreshed
    }
    await performRefresh(startedIn, quiet);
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
  /** Send this credential instead of the access token (an MFA challenge). Never refreshed or retried. */
  bearer?: string;
  /** Do not open the session-expired dialog or tell other tabs when the session is dead. */
  quiet?: boolean;
  signal?: AbortSignal;
  /** A file sent as the whole body, byte for byte, instead of `body`. */
  upload?: { file: Blob; headers: Record<string, string>; onProgress: (fraction: number) => void };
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
  if (options.upload !== undefined) {
    Object.assign(headers, options.upload.headers, { "Content-Type": "application/octet-stream" });
    init.body = options.upload.file;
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
  return finish<T>(await respond(path, options));
}

/** GET a file. Failures are JSON, like everywhere else. */
export async function apiDownload(path: string, signal?: AbortSignal): Promise<Blob> {
  const startedIn = epoch;
  const response = await respond(path, { signal });
  if (!response.ok) {
    return finish<never>(response);
  }
  let file: Blob;
  try {
    file = await response.blob();
  } catch (error) {
    throw signal?.aborted === true ? error : new NetworkError({ cause: error }); // cut half-way: never save a part of a file
  }
  if (epoch !== startedIn) {
    throw sessionChanged();
  }
  return file;
}

/** Send a request with the session's token, refreshing it when needed. Answers of any status but a final 401. */
async function respond(path: string, options: RequestOptions): Promise<Response> {
  const { upload } = options;
  const send = (token: string | null): Promise<Response> =>
    fetchNetwork(url(path), buildInit(options, token), undefined, upload === undefined ? withFetch : (input, init) => xhrFetch(input, init, upload.onProgress));
  const auth = options.auth ?? true;
  if (options.bearer !== undefined) {
    return finish<T>(await fetchNetwork(url(path), buildInit(options, options.bearer)));
  }
  if (!auth) {
    return send(null);
  }
  const quiet = options.quiet ?? false;
  const startedIn = epoch;
  // Before every send: the token in the store must still belong to the session this call began in.
  const sameSession = (): void => {
    if (epoch !== startedIn) {
      reportLoss(quiet);
      throw sessionChanged();
    }
  };
  // F9: an expired (or missing) access token is refreshed BEFORE the call, logout included.
  if (isAccessExpired()) {
    await refreshAccessToken(getAccessToken(), { quiet });
    sameSession();
  }
  const usedToken = getAccessToken();
  const first = await send(usedToken);
  if (first.status !== 401) {
    return first;
  }
  // The server refused the token (revoked, rotated by another tab, clock skew): refresh and
  // retry exactly once.
  sameSession();
  await refreshAccessToken(usedToken, { quiet });
  sameSession();
  const second = await send(getAccessToken());
  if (second.status === 401) {
    const error = toApiError(second, await readBody(second));
    sameSession();
    sessionDied(SESSION_ENDING_CODES.has(error.code) ? error.code : "token_expired");
    reportLoss(quiet);
    throw error;
  }
  return second;
}

/** True when the error means the session is over (used by callers that must not show it twice). */
export function endsSession(error: unknown): boolean {
  return isApiError(error) && error.status === 401 && SESSION_ENDING_CODES.has(error.code);
}

/** Another tab logged out: forget the token and whose it was. */
export function forgetSession(): void {
  nextEpoch();
  owner = null;
  clearAccessSession();
}

/** Forget the session and tell the other tabs (logout path). */
export function endSessionLocally(reason: SessionEndReason): void {
  forgetSession();
  announce({ kind: "session_ended", reason });
}

/** Test seam: forget module state between tests. */
export function resetClientForTests(): void {
  inflight = null;
  epoch = 0;
  signIns = 0;
  owner = null;
  unreportedLoss = null;
  hooks = defaultHooks;
  clearAccessSession();
}
