import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { getAccessToken } from "../api/tokenStore";
import { apiError, installFetch, json, tokenBody, user } from "../test/fetchMock";
import { copy, renderApp } from "../test/render";
import { anonymousRoutes, signedInRoutes } from "../test/setupApi";
import { appReload } from "./appReload";
import { authReducer, type AuthState } from "./AuthContext";

const available = typeof BroadcastChannel !== "undefined";
const REFRESH = "POST /api/auth/token/refresh/";

let other: BroadcastChannel;
beforeEach(() => {
  other = new BroadcastChannel("inventory-auth");
});
afterEach(() => {
  other.close();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe.skipIf(!available)("tabs of one browser (S2-07 review F1)", () => {
  test("another tab signed in as a different user: this tab drops its state and reloads, never mixing identities", async () => {
    const reload = vi.spyOn(appReload, "run").mockImplementation(() => undefined);
    const me1 = user({ id: 7 });
    const me2 = user({ id: 8, email: "other@example.com" });
    const { count } = installFetch({
      [REFRESH]: [() => json(200, tokenBody("token-user-1", me1)), () => json(200, tokenBody("token-user-2", me2))],
      "GET /api/auth/me/": [() => json(200, me1), () => json(200, me2)],
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    other.postMessage({ kind: "signed_in" });
    await waitFor(() => {
      expect(reload).toHaveBeenCalledOnce();
    }, { timeout: 3000 });
    expect(count(REFRESH)).toBe(2);
    expect(getAccessToken()).toBeNull(); // user 2's token is not kept by a tab that showed user 1
  });

  test("a forged session_ended while the cookie is valid is harmless: still signed in, token unchanged by the message", async () => {
    const me = user();
    const { count } = installFetch({
      [REFRESH]: () => json(200, tokenBody("cookie-token", me)),
      "GET /api/auth/me/": () => json(200, me),
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    other.postMessage({ kind: "session_ended", reason: "lost" });
    await waitFor(() => {
      expect(count(REFRESH)).toBe(2);
    }, { timeout: 3000 });
    await waitFor(() => {
      expect(count("GET /api/auth/me/")).toBe(2);
    });
    expect(screen.getByRole("heading", { level: 1, name: "Items" })).toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(getAccessToken()).toBe("cookie-token");
  });

  test("logout in another tab: this tab finds the cookie gone and shows the signed-out login", async () => {
    const me = user();
    installFetch({
      [REFRESH]: [() => json(200, tokenBody("t1", me)), () => apiError(401, "refresh_token_missing", "none")],
      "GET /api/auth/me/": () => json(200, me),
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    other.postMessage({ kind: "session_ended", reason: "logout" });
    expect(await screen.findByText(copy("en", "auth.logged_out_notice"), {}, { timeout: 3000 })).toBeInTheDocument();
    expect(getAccessToken()).toBeNull();
  });

  test("after a logout in another tab, the next user's sign-in there is picked up without a reload (S2-08 review F6)", async () => {
    const reload = vi.spyOn(appReload, "run").mockImplementation(() => undefined);
    const next = user({ id: 8, email: "other@example.com" });
    installFetch({
      ...signedInRoutes(),
      [REFRESH]: [() => json(200, tokenBody("t7", user())), () => apiError(401, "refresh_token_missing", "none"), () => json(200, tokenBody("t8", next))],
      "GET /api/auth/me/": [() => json(200, user()), () => json(200, next)],
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    other.postMessage({ kind: "session_ended", reason: "logout" });
    await screen.findByText(copy("en", "auth.logged_out_notice"), {}, { timeout: 3000 });
    other.postMessage({ kind: "signed_in" });
    expect(await screen.findByRole("heading", { level: 1, name: "Items" }, { timeout: 3000 })).toBeInTheDocument();
    expect(getAccessToken()).toBe("t8");
    expect(reload).not.toHaveBeenCalled();
  });

  test("session lost in another tab: this tab shows the session-expired dialog and keeps its page", async () => {
    const me = user();
    installFetch({
      [REFRESH]: [() => json(200, tokenBody("t1", me)), () => apiError(401, "token_reuse_detected", "again")],
      "GET /api/auth/me/": () => json(200, me),
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    other.postMessage({ kind: "session_ended", reason: "lost" });
    const dialog = await screen.findByRole("alertdialog", {}, { timeout: 3000 });
    expect(within(dialog).getByText("Error code: token_reuse_detected")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Items" })).toBeInTheDocument();
  });

  test("a quiet check that finds the session dead says so instead of showing the old user (review F7)", async () => {
    const me = user();
    installFetch({
      ...signedInRoutes(me),
      [REFRESH]: [() => json(200, tokenBody("t1", me)), () => apiError(401, "token_revoked", "ended")],
      "GET /api/auth/me/": [() => json(200, me), () => apiError(401, "token_revoked", "ended")],
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    other.postMessage({ kind: "refreshed" });
    const dialog = await screen.findByRole("alertdialog", {}, { timeout: 3000 });
    expect(within(dialog).getByText("Error code: token_revoked")).toBeInTheDocument();
  });

  test("a signal storm causes at most one check, not a refresh storm", async () => {
    const me = user();
    const { count } = installFetch({
      [REFRESH]: () => json(200, tokenBody("t", me)),
      "GET /api/auth/me/": () => json(200, me),
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    for (let i = 0; i < 60; i += 1) {
      other.postMessage({ kind: (["refreshed", "signed_in", "session_ended"] as const)[i % 3], ...(i % 3 === 2 ? { reason: "lost" } : {}) });
    }
    await waitFor(() => {
      expect(count(REFRESH)).toBe(2);
    }, { timeout: 3000 });
    await new Promise((resolve) => setTimeout(resolve, 800)); // let any extra wave show up
    expect(count(REFRESH)).toBe(2); // boot + one coalesced check
    expect(count("GET /api/auth/me/")).toBeLessThanOrEqual(3);
  });

  test("a signed-out tab picks up a session another tab just opened", async () => {
    const me = user();
    let signedIn = false;
    installFetch({
      [REFRESH]: () => (signedIn ? json(200, tokenBody("t", me)) : apiError(401, "refresh_token_missing", "none")),
      "GET /api/auth/me/": () => json(200, me),
    });
    await renderApp({ route: "/login" });
    await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") });
    signedIn = true;
    other.postMessage({ kind: "signed_in" });
    expect(await screen.findByRole("heading", { level: 1, name: "Items" }, { timeout: 3000 })).toBeInTheDocument();
  });

  test("an anonymous tab's failed boot does not tell other tabs the session is lost", async () => {
    const heard: unknown[] = [];
    other.onmessage = (event: MessageEvent<unknown>) => heard.push(event.data);
    installFetch(anonymousRoutes());
    await renderApp({ route: "/login" });
    await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(heard).toEqual([]);
  });
});

describe.skipIf(!available)("a login that answers late, while another tab signed in (S2-08 review F5, F6)", () => {
  const a = user({ id: 7 });
  const b = user({ id: 8, email: "other@example.com", tenant: { id: 2, name: "Otra", slug: "otra", currency_code: null } });
  const deferred = (): { promise: Promise<Response>; release: (response: Response) => void } => {
    let release: (response: Response) => void = () => undefined;
    const promise = new Promise<Response>((resolve) => { release = resolve; });
    return { promise, release: (response) => { release(response); } };
  };
  const list = (sku: string): Response =>
    json(200, { count: 1, next: null, previous: null, results: [{ id: 1, sku, name: sku, stock_unit: "bag", net_content_quantity: null, net_content_unit: null, net_content_label: null, is_active: true, forecast: null }] });

  const startLogin = async (): Promise<void> => {
    await renderApp({ route: "/items" }); // the login returns here, to the page the other user has open
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(new RegExp(`^${copy("en", "auth.email")}`)), "maria.perez@costanorte.example");
    await u.type(screen.getByLabelText(new RegExp(`^${copy("en", "auth.password")}`)), "long enough password{Enter}");
  };

  test("the page of the user it replaces is dropped and loaded again", async () => {
    const login = deferred();
    installFetch({
      ...signedInRoutes(b),
      [REFRESH]: [() => apiError(401, "refresh_token_missing", "none"), () => json(200, tokenBody("token-b", b))],
      "POST /api/auth/login/": () => login.promise,
      "GET /api/items/": (call) => list(call.headers.get("Authorization") === "Bearer token-a" ? "ITEM-OF-A" : "ITEM-OF-B"),
    });
    await startLogin();
    other.postMessage({ kind: "signed_in" });
    await screen.findAllByText("ITEM-OF-B", {}, { timeout: 3000 });
    login.release(json(200, tokenBody("token-a", a)));
    await screen.findAllByText("ITEM-OF-A", {}, { timeout: 3000 });
    expect(screen.queryByText("ITEM-OF-B")).toBeNull();
  });

  test("it wins over a session check that then fails: no way back to the login page", async () => {
    const login = deferred();
    const check = deferred();
    const { count } = installFetch({
      ...signedInRoutes(a),
      [REFRESH]: [() => apiError(401, "refresh_token_missing", "none"), () => check.promise],
      "POST /api/auth/login/": () => login.promise,
    });
    await startLogin();
    other.postMessage({ kind: "signed_in" });
    await waitFor(() => {
      expect(count(REFRESH)).toBe(2);
    }, { timeout: 3000 });
    login.release(json(200, tokenBody("token-a", a)));
    await screen.findByRole("heading", { level: 1, name: "Items" });
    check.release(apiError(401, "refresh_token_missing", "none"));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.getByRole("heading", { level: 1, name: "Items" })).toBeInTheDocument();
    expect(getAccessToken()).toBe("token-a");
  });
});

describe("late answers about the user (S2-08 review F2)", () => {
  const shown = user({ id: 7 });
  const base: AuthState = { status: "active", user: shown, sessionExpired: false, notice: null, bootError: null, sessionCode: null };

  test("a reload never replaces the user on screen or signs anyone in", () => {
    expect(authReducer(base, { type: "user_reloaded", user: user({ id: 8 }) })).toBe(base);
    const anonymous: AuthState = { ...base, status: "anonymous", user: null };
    expect(authReducer(anonymous, { type: "user_reloaded", user: shown })).toBe(anonymous);
    expect(authReducer(base, { type: "user_reloaded", user: user({ id: 7, role: "viewer" }) }).user?.role).toBe("viewer");
  });
});
