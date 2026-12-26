import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { changePassword, fetchMe, logoutRequest } from "./auth";
import { apiRequest, configureClient, endSessionLocally, refreshAccessToken, REFRESH_PATH, startSession, type ClientHooks } from "./client";
import { ApiError, NetworkError, parseRetryAfter } from "./errors";
import { clearAccessSession, getAccessToken, setAccessToken } from "./tokenStore";
import { apiError, installFetch, json, tokenBody, user } from "../test/fetchMock";

const REFRESH = `POST ${REFRESH_PATH}`;

function hooks(overrides: Partial<ClientHooks> = {}): ClientHooks & { lost: string[]; online: boolean[] } {
  const lost: string[] = [];
  const online: boolean[] = [];
  return {
    lost,
    online,
    getLanguage: () => "es",
    onSessionLost: (code) => lost.push(code),
    onRemoteSignal: () => undefined,
    onRefreshed: () => undefined,
    onIdentityChanged: () => undefined,
    onNoActiveTenant: () => undefined,
    onConnectivity: (value) => online.push(value),
    ...overrides,
  };
}

let stop: () => void = () => undefined;
function wire(overrides: Partial<ClientHooks> = {}): ReturnType<typeof hooks> {
  const h = hooks(overrides);
  stop = configureClient(h);
  return h;
}

beforeEach(() => {
  setAccessToken("access-1", 600);
});
afterEach(() => {
  stop();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("request headers", () => {
  test("sends Bearer token and Accept-Language, never the refresh header, never reads a cookie", async () => {
    wire();
    const { calls } = installFetch({ "GET /api/things/": () => json(200, { ok: true }) });
    await apiRequest("/api/things/");
    const call = calls[0];
    expect(call?.headers.get("Authorization")).toBe("Bearer access-1");
    expect(call?.headers.get("Accept-Language")).toBe("es");
    expect(call?.headers.has("X-Auth-Refresh")).toBe(false);
    expect(call?.credentials).toBeUndefined(); // default: same-origin only
  });

  test("login-style calls (auth: false) carry no Authorization header", async () => {
    wire();
    const { calls } = installFetch({ "POST /api/auth/login/": () => json(200, {}) });
    await apiRequest("/api/auth/login/", { method: "POST", auth: false, body: { email: "a@b.co", password: "x" } });
    expect(calls[0]?.headers.has("Authorization")).toBe(false);
  });

  test("refresh sends X-Auth-Refresh: 1 with credentials include, and only refresh does", async () => {
    wire();
    const { calls } = installFetch({ [REFRESH]: () => json(200, tokenBody("access-2")) });
    await refreshAccessToken("access-1");
    expect(calls[0]?.headers.get("X-Auth-Refresh")).toBe("1");
    expect(calls[0]?.credentials).toBe("include");
    expect(getAccessToken()).toBe("access-2");
  });
});

describe("single-flight refresh", () => {
  test("concurrent requests with an expired token share ONE refresh", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    setAccessToken("old", 600);
    vi.setSystemTime(Date.now() + 11 * 60_000); // access token expired by the clock
    wire();
    const { calls, count } = installFetch({
      [REFRESH]: async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
        return json(200, tokenBody("fresh"));
      },
      "GET /api/a/": () => json(200, { a: 1 }),
      "GET /api/b/": () => json(200, { b: 1 }),
      "GET /api/c/": () => json(200, { c: 1 }),
    });
    await Promise.all([apiRequest("/api/a/"), apiRequest("/api/b/"), apiRequest("/api/c/")]);
    expect(count(REFRESH)).toBe(1);
    const dataCalls = calls.filter((c) => c.path !== REFRESH_PATH);
    expect(dataCalls.map((c) => c.headers.get("Authorization"))).toEqual(["Bearer fresh", "Bearer fresh", "Bearer fresh"]);
  });

  test("concurrent 401s share one refresh and each request is retried once", async () => {
    wire();
    const { count } = installFetch({
      [REFRESH]: async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
        return json(200, tokenBody("rotated"));
      },
      "GET /api/a/": [() => apiError(401, "token_invalid"), () => json(200, { a: 1 })],
      "GET /api/b/": [() => apiError(401, "token_invalid"), () => json(200, { b: 1 })],
    });
    const [a, b] = await Promise.all([apiRequest<{ a: number }>("/api/a/"), apiRequest<{ b: number }>("/api/b/")]);
    expect(a.a).toBe(1);
    expect(b.b).toBe(1);
    expect(count(REFRESH)).toBe(1);
    expect(count("GET /api/a/")).toBe(2);
    expect(count("GET /api/b/")).toBe(2);
  });

  test("a request that failed with a token another caller already replaced does not refresh again", async () => {
    wire();
    const { count } = installFetch({ [REFRESH]: () => json(200, tokenBody("n2")) });
    await refreshAccessToken("access-1");
    await refreshAccessToken("access-1"); // stale token again: the store already holds a newer one
    expect(count(REFRESH)).toBe(1);
  });

  test("the refresh runs under a Web Lock; a tab that waited refreshes itself with the cookie (no token is shared)", async () => {
    wire();
    const lockNames: string[] = [];
    vi.stubGlobal("navigator", {
      ...navigator,
      locks: {
        request: async (name: string, callback: () => Promise<unknown>) => {
          lockNames.push(name);
          return callback();
        },
      },
    });
    const { count } = installFetch({ [REFRESH]: () => json(200, tokenBody("mine-from-cookie")) });
    await refreshAccessToken("access-1");
    expect(lockNames).toEqual(["inventory-token-refresh"]);
    expect(count(REFRESH)).toBe(1);
    expect(getAccessToken()).toBe("mine-from-cookie");
  });
});

describe("identity check inside the refresh (review F7)", () => {
  const setup = (body: unknown): { onIdentityChanged: ReturnType<typeof vi.fn>; h: ReturnType<typeof hooks>; count: (key: string) => number } => {
    const onIdentityChanged = vi.fn();
    const h = wire({ onIdentityChanged });
    startSession({ ...tokenBody("access-1"), user: user({ id: 7 }) });
    const { count } = installFetch({
      [REFRESH]: () => json(200, body),
      "POST /api/things/": (call) => (call.headers.get("Authorization") === "Bearer access-1" ? apiError(401, "token_expired") : json(201, {})),
    });
    return { onIdentityChanged, h, count };
  };

  test("the same user: the save is retried with the new token", async () => {
    const { onIdentityChanged, count } = setup(tokenBody("t7", user({ id: 7 })));
    await apiRequest("/api/things/", { method: "POST", body: {} });
    expect(count("POST /api/things/")).toBe(2);
    expect(onIdentityChanged).not.toHaveBeenCalled();
  });

  test("another user: the token is never stored, no waiting save goes out, the app is told to reload", async () => {
    const { onIdentityChanged, h, count } = setup(tokenBody("t8", user({ id: 8 })));
    const saves = [1, 2].map(() => apiRequest("/api/things/", { method: "POST", body: {} }).catch((e: unknown) => e));
    const [first] = await Promise.all(saves);
    expect(first).toMatchObject({ status: 401, code: "identity_changed" });
    expect(getAccessToken()).toBeNull();
    expect(onIdentityChanged).toHaveBeenCalled();
    expect(h.lost).toEqual([]);
    expect(count("POST /api/things/")).toBe(2); // the two first attempts, no retry
  });

  test("an answer that does not say whose token it is gets refused", async () => {
    const { count } = setup(tokenBody("t?"));
    await expect(apiRequest("/api/things/", { method: "POST", body: {} })).rejects.toMatchObject({ code: "unexpected_response" });
    expect(getAccessToken()).toBe("access-1");
    expect(count("POST /api/things/")).toBe(1);
  });
});

describe("work left over from an earlier session (S2-08 review)", () => {
  /** User 7 is signed in; `key` waits for release(); then 7 logs out and, when asked, 8 signs in. */
  const later = (key: string, others: Record<string, () => Response> = {}): { release: (r: Response) => void; next: (signIn: boolean) => void; count: (key: string) => number; h: ReturnType<typeof hooks> } => {
    const h = wire();
    startSession({ ...tokenBody("token-7"), user: user({ id: 7 }) });
    let release: (response: Response) => void = () => undefined;
    const { count } = installFetch({ [key]: () => new Promise<Response>((resolve) => { release = resolve; }), ...others });
    return {
      h,
      count,
      release: (response) => { release(response); },
      next: (signIn) => {
        endSessionLocally("logout");
        if (signIn) startSession({ ...tokenBody("token-8"), user: user({ id: 8 }) });
      },
    };
  };
  const failure = (promise: Promise<unknown>): Promise<unknown> => promise.then(() => "resolved", (e: unknown) => e);

  test("a save of the previous user is never sent again with the next user's token (F1)", async () => {
    const s = later("POST /api/things/");
    const save = failure(apiRequest("/api/things/", { method: "POST", body: {} }));
    s.next(true);
    s.release(apiError(401, "token_revoked"));
    expect(await save).toMatchObject({ code: "identity_changed" });
    expect(s.count("POST /api/things/")).toBe(1);
    expect(s.count(REFRESH)).toBe(0);
    expect(getAccessToken()).toBe("token-8");
    expect(s.h.lost).toEqual([]);
  });

  test("a save waiting for the previous user's refresh is not sent for the next one (F1)", async () => {
    const s = later(REFRESH, { "POST /api/things/": () => json(201, {}) });
    setAccessToken("token-7-old", 0);
    const save = failure(apiRequest("/api/things/", { method: "POST", body: {} }));
    await vi.waitFor(() => { expect(s.count(REFRESH)).toBe(1); });
    s.next(true);
    s.release(apiError(401, "token_revoked"));
    expect(await save).toMatchObject({ code: "identity_changed" });
    expect(s.count("POST /api/things/")).toBe(0);
    expect(getAccessToken()).toBe("token-8"); // the late 401 does not end the new session either
  });

  test.each([[true, "token-8"], [false, null]])("a late password change stores no token (F2; next user signed in: %s)", async (signIn, expected) => {
    const s = later("POST /api/auth/password/change/");
    const change = failure(changePassword({ current_password: "a", new_password: "b" }));
    s.next(signIn);
    s.release(json(200, tokenBody("late-token-7")));
    expect(await change).toMatchObject({ code: "identity_changed" });
    expect(getAccessToken()).toBe(expected);
  });

  test("the next user's request does not wait for, or fail with, the previous user's refresh (F6)", async () => {
    const s = later(REFRESH, { "GET /api/things/": () => json(200, { ok: true }) });
    setAccessToken("token-7-old", 0);
    const old = failure(refreshAccessToken("token-7-old"));
    await vi.waitFor(() => { expect(s.count(REFRESH)).toBe(1); });
    const releaseOld = s.release;
    s.next(true);
    setAccessToken("token-8-old", 0);
    const things = failure(apiRequest("/api/things/"));
    await vi.waitFor(() => { expect(s.count(REFRESH)).toBe(2); });
    releaseOld(json(200, tokenBody("token-8-new", user({ id: 8 }))));
    expect(await things).toBe("resolved");
    expect(getAccessToken()).toBe("token-8-new");
    void old;
  });

  test("a refresh that waited for the lock while the session changed is never sent (F6)", async () => {
    let grant: () => void = () => undefined;
    vi.stubGlobal("navigator", {
      locks: { request: (_name: string, fn: () => Promise<unknown>) => new Promise<void>((resolve) => { grant = resolve; }).then(fn) },
    });
    const s = later(REFRESH);
    setAccessToken("token-7-old", 0);
    const old = failure(refreshAccessToken("token-7-old"));
    s.next(false);
    grant();
    expect(await old).toMatchObject({ code: "identity_changed" });
    expect(s.count(REFRESH)).toBe(0);
  });

  test("a late /me answer about the previous user is refused (F2)", async () => {
    const s = later("GET /api/auth/me/");
    const me = failure(fetchMe());
    s.next(true);
    s.release(json(200, user({ id: 7 })));
    expect(await me).toMatchObject({ code: "identity_changed" });
  });

  test("a loud save that shares a quiet refresh still reports the lost session, once (F3)", async () => {
    const s = later(REFRESH);
    setAccessToken("token-7-old", 0);
    const quiet = failure(refreshAccessToken("token-7-old", { quiet: true }));
    const saves = [1, 2].map(() => failure(apiRequest("/api/things/", { method: "POST", body: {} })));
    await vi.waitFor(() => { expect(s.count(REFRESH)).toBe(1); });
    s.release(apiError(401, "token_revoked"));
    await Promise.all([quiet, ...saves]);
    expect(s.count(REFRESH)).toBe(1);
    expect(s.h.lost).toEqual(["token_revoked"]);
  });
});

describe("refresh timeout (review F3)", () => {
  test("a refresh that never answers is abandoned after 15 s, the session is kept and the lock is released", async () => {
    vi.useFakeTimers();
    const h = wire();
    let lockHeldUntilDone = false;
    vi.stubGlobal("navigator", {
      ...navigator,
      locks: {
        request: async (_name: string, callback: () => Promise<unknown>) => {
          try {
            return await callback();
          } finally {
            lockHeldUntilDone = true;
          }
        },
      },
    });
    vi.stubGlobal("fetch", vi.fn((_input: unknown, init?: RequestInit) => new Promise<Response>((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    })));
    const outcome = refreshAccessToken("access-1").catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(14_000);
    expect(lockHeldUntilDone).toBe(false);
    await vi.advanceTimersByTimeAsync(1_500);
    expect(await outcome).toBeInstanceOf(NetworkError);
    expect(lockHeldUntilDone).toBe(true);
    expect(h.lost).toEqual([]);
    expect(h.online).toContain(false);
    expect(getAccessToken()).toBe("access-1");
  });
});

describe("logout racing a refresh (review F4)", () => {
  test("a refresh that finishes after logout does not put a token back", async () => {
    wire();
    let release: (response: Response) => void = () => undefined;
    installFetch({
      [REFRESH]: () => new Promise<Response>((resolve) => {
        release = resolve;
      }),
    });
    const pending = refreshAccessToken("access-1").catch((e: unknown) => e);
    await vi.waitFor(() => {
      expect(typeof release).toBe("function");
    });
    endSessionLocally("logout");
    release(json(200, tokenBody("late-token")));
    expect(await pending).toBeInstanceOf(ApiError);
    expect(getAccessToken()).toBeNull();
  });

  test("a quiet refresh failure (anonymous boot) neither opens the dialog nor tells other tabs", async () => {
    const h = wire();
    clearAccessSession();
    const heard: unknown[] = [];
    const other = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("inventory-auth");
    if (other !== null) other.onmessage = (event: MessageEvent<unknown>) => heard.push(event.data);
    installFetch({ [REFRESH]: () => apiError(401, "refresh_token_missing", "none") });
    await expect(refreshAccessToken(null, { quiet: true })).rejects.toMatchObject({ code: "refresh_token_missing" });
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(h.lost).toEqual([]);
    expect(heard).toEqual([]);
    other?.close();
  });

  test("a loud session loss tells other tabs with a signal that holds no code or token", async () => {
    wire();
    const heard: unknown[] = [];
    const other = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("inventory-auth");
    if (other !== null) other.onmessage = (event: MessageEvent<unknown>) => heard.push(event.data);
    installFetch({ [REFRESH]: () => apiError(401, "token_reuse_detected", "again") });
    await refreshAccessToken("access-1").catch(() => undefined);
    await new Promise((resolve) => setTimeout(resolve, 30));
    if (other !== null) expect(heard).toEqual([{ kind: "session_ended", reason: "lost" }]);
    other?.close();
  });
});

describe("Retry-After bounds (review F6)", () => {
  test.each([
    ["30", {}, 30],
    ["999999", {}, 3600],
    ["-5", {}, null],
    ["abc", {}, null],
    ["NaN", {}, null],
    ["Infinity", {}, null],
    ["", {}, null],
    [null, { retry_after: 900 }, 900],
    [null, { retry_after: 10 ** 9 }, 3600],
    [null, { retry_after: -1 }, null],
    [null, { retry_after: "soon" }, null],
    ["Wed, 21 Oct 2026 07:28:00 GMT", {}, null],
  ])("header %j body %j gives %j", (header, body, expected) => {
    expect(parseRetryAfter(header, body)).toBe(expected);
  });
});

describe("retry once", () => {
  test("a 401 refreshes and retries the original request once", async () => {
    wire();
    const { calls, count } = installFetch({
      [REFRESH]: () => json(200, tokenBody("n2")),
      "GET /api/things/": [() => apiError(401, "token_expired"), () => json(200, { ok: 1 })],
    });
    await expect(apiRequest("/api/things/")).resolves.toEqual({ ok: 1 });
    expect(count("GET /api/things/")).toBe(2);
    expect(calls[2]?.headers.get("Authorization")).toBe("Bearer n2");
  });

  test("a second 401 ends the session; the request is not retried a third time", async () => {
    const h = wire();
    const { count } = installFetch({
      [REFRESH]: () => json(200, tokenBody("n2")),
      "GET /api/things/": () => apiError(401, "token_invalid", "bad"),
    });
    await expect(apiRequest("/api/things/")).rejects.toMatchObject({ status: 401, code: "token_invalid" });
    expect(count("GET /api/things/")).toBe(2);
    expect(count(REFRESH)).toBe(1);
    expect(h.lost).toEqual(["token_invalid"]);
    expect(getAccessToken()).toBeNull();
  });
});

describe("refresh failure paths", () => {
  test.each(["token_reuse_detected", "token_revoked", "mfa_required_relogin", "token_invalid", "token_expired", "refresh_token_missing"])(
    "%s clears auth and reports the session lost",
    async (code) => {
      const h = wire();
      installFetch({
        [REFRESH]: () => apiError(401, code, "Sign in again."),
        "GET /api/things/": () => apiError(401, "token_expired"),
      });
      await expect(apiRequest("/api/things/")).rejects.toMatchObject({ status: 401, code });
      expect(h.lost).toEqual([code]);
      expect(getAccessToken()).toBeNull();
    },
  );

  test("a rate-limited refresh keeps the session and reports the 429 with Retry-After", async () => {
    const h = wire();
    installFetch({
      [REFRESH]: () => apiError(429, "rate_limited", "slow down", { retry_after: 30 }),
      "GET /api/things/": () => apiError(401, "token_expired"),
    });
    const error = await apiRequest("/api/things/").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).retryAfter).toBe(30);
    expect(h.lost).toEqual([]);
    expect(getAccessToken()).toBe("access-1");
  });

  test("a network failure during refresh keeps the session and is reported as offline", async () => {
    const h = wire();
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === REFRESH_PATH) throw new TypeError("Failed to fetch");
      return apiError(401, "token_expired");
    }));
    await expect(apiRequest("/api/things/")).rejects.toBeInstanceOf(NetworkError);
    expect(h.lost).toEqual([]);
    expect(h.online).toContain(false);
    expect(getAccessToken()).toBe("access-1");
  });

  test("a malformed refresh answer is an error, not a silent success", async () => {
    wire();
    clearAccessSession();
    installFetch({ [REFRESH]: () => json(200, { nothing: true }) });
    await expect(refreshAccessToken(null)).rejects.toMatchObject({ code: "unexpected_response" });
  });
});

describe("errors", () => {
  test("429 carries Retry-After from the header", async () => {
    wire();
    installFetch({ "POST /api/auth/login/": () => apiError(429, "rate_limited", "wait", {}) });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ code: "rate_limited", detail: "wait" }), { status: 429, headers: { "Retry-After": "42" } })));
    const error = await apiRequest("/api/auth/login/", { method: "POST", auth: false, body: {} }).catch((e: unknown) => e);
    expect((error as ApiError).retryAfter).toBe(42);
  });

  test("429 carries retry_after from the body (account_locked)", async () => {
    wire();
    installFetch({ "POST /api/auth/login/": () => apiError(429, "account_locked", "locked", { retry_after: 900 }) });
    const error = await apiRequest("/api/auth/login/", { method: "POST", auth: false, body: {} }).catch((e: unknown) => e);
    expect(error).toMatchObject({ status: 429, code: "account_locked", retryAfter: 900 });
  });

  test("a failed fetch is a NetworkError and marks the app offline; an answer marks it online", async () => {
    const h = wire();
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(apiRequest("/api/things/")).rejects.toBeInstanceOf(NetworkError);
    expect(h.online).toEqual([false]);
    installFetch({ "GET /api/things/": () => json(200, {}) });
    await apiRequest("/api/things/");
    expect(h.online).toEqual([false, true]);
  });

  test("a non-JSON 502 becomes a server_error with its status", async () => {
    wire();
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>Bad gateway</html>", { status: 502 })));
    await expect(apiRequest("/api/things/")).rejects.toMatchObject({ status: 502, code: "server_error" });
  });

  test("a 403 no_active_tenant tells the app", async () => {
    const onNoActiveTenant = vi.fn();
    wire({ onNoActiveTenant });
    installFetch({ "GET /api/things/": () => apiError(403, "no_active_tenant", "none") });
    await expect(apiRequest("/api/things/")).rejects.toMatchObject({ status: 403 });
    expect(onNoActiveTenant).toHaveBeenCalledOnce();
  });

  test("request id comes from X-Request-ID", async () => {
    wire();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ code: "server_error", detail: "x" }), { status: 500, headers: { "X-Request-ID": "req_1" } })));
    await expect(apiRequest("/api/things/")).rejects.toMatchObject({ requestId: "req_1" });
  });
});

describe("logout (S2-01 F9)", () => {
  test("with an expired access token it refreshes first, then logs out with the new token", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    setAccessToken("expired", 600);
    vi.setSystemTime(Date.now() + 11 * 60_000);
    const h = wire();
    const { calls } = installFetch({
      [REFRESH]: () => json(200, tokenBody("fresh")),
      "POST /api/auth/token/logout/": () => json(200, { status: "logged_out" }),
    });
    await expect(logoutRequest()).resolves.toBe("revoked");
    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([REFRESH, "POST /api/auth/token/logout/"]);
    expect(calls[1]?.headers.get("Authorization")).toBe("Bearer fresh");
    expect(getAccessToken()).toBeNull();
    expect(h.lost).toEqual([]);
  });

  test("when the session is already dead the user is signed out without the expired dialog", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    setAccessToken("expired", 600);
    vi.setSystemTime(Date.now() + 11 * 60_000);
    const h = wire();
    installFetch({ [REFRESH]: () => apiError(401, "token_expired", "expired") });
    await expect(logoutRequest()).resolves.toBe("already_ended");
    expect(h.lost).toEqual([]);
    expect(getAccessToken()).toBeNull();
  });

  test("a network failure on logout still clears memory and says so", async () => {
    wire();
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(logoutRequest()).rejects.toBeInstanceOf(NetworkError);
    expect(getAccessToken()).toBeNull();
  });
});

describe("secrets", () => {
  test("tokens never reach the console or web storage", async () => {
    wire();
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => undefined));
    installFetch({ [REFRESH]: () => json(200, tokenBody("secret-token-value")), "GET /api/things/": [() => apiError(401, "token_expired"), () => json(200, {})] });
    await apiRequest("/api/things/");
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
    expect(JSON.stringify({ ...window.localStorage })).not.toContain("secret-token-value");
    expect(JSON.stringify({ ...window.sessionStorage })).not.toContain("secret-token-value");
    expect(document.cookie).not.toContain("secret-token-value");
  });
});
