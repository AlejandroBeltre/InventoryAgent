import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";

import { apiRequest } from "../api/client";
import { setOnline } from "../api/connectivity";
import type { Role } from "../api/types";
import { navItemFor, visibleNav } from "../auth/roles";
import { apiError, installFetch, json, tokenBody, user, userWithRole, type Handler } from "../test/fetchMock";
import { copy, renderApp, type Key } from "../test/render";
import { anonymousRoutes, signedInRoutes } from "../test/setupApi";

afterEach(() => {
  vi.unstubAllGlobals();
});

/** Text a person sees: the icon glyphs (aria-hidden ligature text) are not part of it. */
function visibleText(element: Element): string {
  const clone = element.cloneNode(true) as Element;
  clone.querySelectorAll(".mi").forEach((icon) => icon.remove());
  return clone.textContent ?? "";
}

const ALL = ["items", "suppliers", "sales", "supplier_parts", "purchases", "stock"] as const;

describe("role-aware navigation", () => {
  test.each<[Role, boolean]>([
    ["admin", true],
    ["buyer", true],
    ["approver", false],
    ["viewer", false],
  ])("%s sees the proposals and the six data destinations, Import only if %s, Team verification only as administrator", async (role, canImport) => {
    installFetch(signedInRoutes(userWithRole(role)));
    await renderApp({ route: "/items" });
    const nav = await screen.findByRole("navigation", { name: copy("en", "a11y.main_nav") });
    const names = within(nav).getAllByRole("link").map(visibleText);
    expect(names).toEqual([copy("en", "nav.proposals"), ...ALL.map((id) => copy("en", navItemFor(id).labelKey)), ...(canImport ? [copy("en", "nav.import")] : []), ...(role === "admin" ? [copy("en", "nav.team")] : [])]);
    expect(within(nav).getByRole("link", { name: "Items" })).toHaveAttribute("aria-current", "page");
  });

  test("visibleNav fails closed for an unknown or missing role", () => {
    expect(visibleNav(null)).toEqual([]);
    expect(visibleNav("superuser" as Role)).toEqual([]);
  });

  test.each<Role>(["approver", "viewer"])("%s opening /import by URL gets Forbidden with the code", async (role) => {
    installFetch(signedInRoutes(userWithRole(role)));
    await renderApp({ route: "/import" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "state.forbidden_title") })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Error code: forbidden");
    expect(screen.getByRole("alert")).toHaveTextContent(`Your role (${copy("en", `role.${role}`)})`);
  });

  test.each<Role>(["admin", "buyer"])("%s opening /import gets the wizard", async (role) => {
    installFetch(signedInRoutes(userWithRole(role)));
    await renderApp({ route: "/import" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "import.title") })).toBeInTheDocument();
  });
});

describe("shell", () => {
  test("top bar: logo, organisation, language switch, account menu; skip link first; main is focusable", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    const skip = screen.getByRole("link", { name: copy("en", "a11y.skip_to_content") });
    expect(skip).toHaveAttribute("href", "#main");
    expect(document.querySelector("header svg[aria-hidden='true']")).not.toBeNull();
    expect(screen.getByText(copy("en", "app.name"))).toBeInTheDocument();
    const org = screen.getByText("Distribuidora Costa Norte");
    expect(org.parentElement).toHaveTextContent(`${copy("en", "shell.organisation")}: Distribuidora Costa Norte`);
    expect(screen.getByRole("group", { name: copy("en", "user.language") })).toBeInTheDocument();
    expect(screen.getByRole("main")).toHaveAttribute("tabindex", "-1");
    await waitFor(() => {
      expect(document.title).toBe(`Items \u00B7 ${copy("en", "app.name")}`);
    });
  });

  test("navigating moves focus to main", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/items" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("link", { name: "Sales" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Sales" })).toBeInTheDocument();
    expect(screen.getByRole("main")).toHaveFocus();
  });

  test("account menu: opens on click, focuses the first item, arrows cycle, Escape closes and returns focus", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/items" });
    const u = userEvent.setup();
    const button = await screen.findByRole("button", { name: new RegExp(copy("en", "user.menu")) });
    expect(button).toHaveAttribute("aria-expanded", "false");
    await u.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    const items = screen.getAllByRole("menuitem");
    expect(items.map(visibleText)).toEqual([copy("en", "security.title"), copy("en", "user.change_password"), copy("en", "user.logout")]);
    expect(items[0]).toHaveFocus();
    expect(screen.getByRole("menu")).toHaveTextContent("Signed in as maria.perez@costanorte.example");
    await u.keyboard("{ArrowDown}");
    expect(items[1]).toHaveFocus();
    await u.keyboard("{ArrowDown}{ArrowDown}");
    expect(items[0]).toHaveFocus();
    await u.keyboard("{Escape}");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveFocus();
  });

  test("account menu: Change password opens the form", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/items" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: new RegExp(copy("en", "user.menu")) }));
    await u.click(screen.getByRole("menuitem", { name: copy("en", "user.change_password") }));
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "pw.title") })).toBeInTheDocument();
  });

  test("unknown path inside the app is Not found with the code", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/nope/nothing" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "state.not_found_title") })).toBeInTheDocument();
    expect(screen.getByText("Error code: not_found")).toBeInTheDocument();
  });

  test("boot failure (server down) is a server error with the code and Retry, never a blank page", async () => {
    installFetch({ "POST /api/auth/token/refresh/": () => new Response("down", { status: 503 }) });
    await renderApp({ route: "/items" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "state.server_error_title") })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Error code: server_error");
    expect(screen.getByRole("button", { name: copy("en", "common.retry") })).toBeInTheDocument();
  });

  test.each([
    ["en", "Too many requests. Wait 840 seconds and try again."],
    ["es", "Demasiadas solicitudes. Espere 840 segundos e inténtelo de nuevo."],
  ] as const)("too many page reloads say so and how long to wait, not a server failure (S2-42, %s)", async (language, message) => {
    const signedIn = signedInRoutes();
    installFetch({
      ...signedIn,
      "POST /api/auth/token/refresh/": [() => apiError(429, "rate_limited", "server text", { retry_after: 840 }), signedIn["POST /api/auth/token/refresh/"] as Handler],
    });
    await renderApp({ route: "/nope/nothing", language });
    expect(await screen.findByRole("heading", { level: 1, name: copy(language, "state.load_failed_title") })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText(copy(language, "state.server_error_title"))).toBeNull();
    expect(screen.queryByText(copy(language, "state.server_error_body"))).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: copy(language, "common.retry") }));
    expect(await screen.findByRole("heading", { level: 1, name: copy(language, "state.not_found_title") })).toBeInTheDocument();
  });

  test("boot offline is the network error with its code", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await renderApp({ route: "/items" });
    expect(await screen.findByRole("alert")).toHaveTextContent("Error code: network_error");
  });

  test("loading state while the session is restored", async () => {
    installFetch({ "POST /api/auth/token/refresh/": () => new Promise<Response>(() => undefined) });
    await renderApp({ route: "/items" });
    expect(screen.getByRole("status")).toHaveTextContent(copy("en", "state.loading"));
    expect(document.querySelector("[aria-busy='true']")).not.toBeNull();
  });
});

describe("no active organisation", () => {
  test.each(["no_membership", "membership_inactive", "tenant_inactive", "user_inactive"] as const)("%s: reason, code, only change password and log out", async (reason) => {
    installFetch(signedInRoutes(user({ state: "no_active_tenant", tenant: null, role: null, denial_reason: reason })));
    await renderApp({ route: "/items" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "tenant.none_title") })).toBeInTheDocument();
    expect(screen.getByText(copy("en", `tenant.reason.${reason}`))).toBeInTheDocument();
    expect(screen.getByText("Error code: no_active_tenant")).toBeInTheDocument();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.getByRole("link", { name: copy("en", "user.change_password") })).toHaveAttribute("href", "/change-password");
    expect(screen.getByRole("button", { name: copy("en", "user.logout") })).toBeInTheDocument();
  });

  test("password change stays reachable and Cancel returns to the no-organisation page", async () => {
    installFetch(signedInRoutes(user({ state: "no_active_tenant", tenant: null, role: null, denial_reason: "no_membership" })));
    await renderApp({ route: "/change-password" });
    expect(await screen.findByRole("link", { name: copy("en", "common.cancel") })).toHaveAttribute("href", "/no-organisation");
  });

  test("a data call answering 403 no_active_tenant moves the app to that state", async () => {
    installFetch({
      "POST /api/auth/token/refresh/": () => json(200, tokenBody("t", user())),
      "GET /api/auth/me/": [() => json(200, user()), () => json(200, user({ state: "no_active_tenant", tenant: null, role: null, denial_reason: "tenant_inactive" }))],
      "GET /api/items/": () => apiError(403, "no_active_tenant", "Your account has no active organisation."),
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    await act(async () => {
      await apiRequest("/api/items/").catch(() => undefined);
    });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "tenant.none_title") })).toBeInTheDocument();
  });
});

describe("offline", () => {
  test("banner appears when the browser goes offline and a restored notice follows", async () => {
    installFetch(signedInRoutes());
    // A page that loads nothing: any answer that arrives later would mark the app online again.
    await renderApp({ route: "/no-such-page" });
    await screen.findByRole("heading", { level: 1, name: copy("en", "state.not_found_title") });
    act(() => setOnline(false));
    expect(await screen.findByText(copy("en", "state.offline"))).toBeInTheDocument();
    act(() => setOnline(true));
    expect(await screen.findByText(copy("en", "state.back_online"))).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "state.offline"))).toBeNull();
  });
});

describe("session expired dialog", () => {
  async function expire(): Promise<void> {
    await act(async () => {
      await apiRequest("/api/things/").catch(() => undefined);
    });
  }

  test("appears when refresh fails, keeps the form data, is not dismissible, and signs in again in place", async () => {
    const me = user();
    let refreshCalls = 0;
    installFetch({
      "POST /api/auth/token/refresh/": () => {
        refreshCalls += 1;
        return refreshCalls === 1 ? json(200, tokenBody("t1", me)) : apiError(401, "token_reuse_detected", "This refresh token was already used. Sign in again.");
      },
      "GET /api/auth/me/": () => json(200, me),
      "GET /api/things/": () => apiError(401, "token_expired", "expired"),
      "POST /api/auth/login/": () => json(200, tokenBody("t2", me)),
    });
    await renderApp({ route: "/change-password" });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^New password/), "half-typed-password");
    await expire();

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByRole("heading", { name: copy("en", "state.session_expired_title") })).toBeInTheDocument();
    expect(within(dialog).getByText("Error code: token_reuse_detected")).toBeInTheDocument();
    expect(within(dialog).getByLabelText(/^Email/)).toHaveValue(me.email);
    expect(within(dialog).getByLabelText(/^Email/)).toHaveAttribute("readonly");
    expect(within(dialog).getByLabelText(/^Password/)).toHaveFocus();
    // the page behind keeps what the user typed
    expect(screen.getByLabelText(/^New password/, { selector: "input" })).toHaveValue("half-typed-password");
    // Esc must not close it
    const cancel = new Event("cancel", { cancelable: true });
    dialog.dispatchEvent(cancel);
    expect(cancel.defaultPrevented).toBe(true);
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();

    await u.type(within(dialog).getByLabelText(/^Password/), "my-password");
    await u.click(within(dialog).getByRole("button", { name: copy("en", "state.session_expired_cta") }));
    await waitFor(() => {
      expect(screen.queryByRole("alertdialog")).toBeNull();
    });
    expect(screen.getByLabelText(/^New password/)).toHaveValue("half-typed-password");
    expect(screen.getByRole("heading", { level: 1, name: copy("en", "pw.title") })).toBeInTheDocument();
  });

  test("a wrong password inside the dialog shows err.login_failed there", async () => {
    const me = user();
    let refreshCalls = 0;
    installFetch({
      "POST /api/auth/token/refresh/": () => (++refreshCalls === 1 ? json(200, tokenBody("t1", me)) : apiError(401, "token_revoked", "This session was ended.")),
      "GET /api/auth/me/": () => json(200, me),
      "GET /api/things/": () => apiError(401, "token_expired", "expired"),
      "POST /api/auth/login/": () => apiError(401, "invalid_credentials", "no"),
    });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    await expire();
    const dialog = await screen.findByRole("alertdialog");
    const u = userEvent.setup();
    await u.type(within(dialog).getByLabelText(/^Password/), "wrong");
    await u.click(within(dialog).getByRole("button", { name: copy("en", "state.session_expired_cta") }));
    expect(await within(dialog).findByText(copy("en", "err.login_failed"))).toBeInTheDocument();
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  });
});

describe("language", () => {
  test("EN to ES switches every visible string, <html lang>, and is remembered for the user", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/items", language: "en" });
    const u = userEvent.setup();
    await screen.findByRole("heading", { level: 1, name: "Items" });
    expect(document.documentElement.lang).toBe("en");
    await u.click(screen.getByRole("button", { name: copy("es", "lang.es") }));
    expect(await screen.findByRole("heading", { level: 1, name: "Artículos" })).toBeInTheDocument();
    expect(document.documentElement.lang).toBe("es");
    expect(screen.getByRole("button", { name: copy("es", "lang.es") })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("navigation", { name: copy("es", "a11y.main_nav") })).toBeInTheDocument();
    expect(window.localStorage.getItem("inventory.language")).toBe("es");
    expect(window.localStorage.getItem("inventory.language.user.7")).toBe("es");
  });

  test("a signed-in user's own saved language wins after login", async () => {
    window.localStorage.setItem("inventory.language.user.7", "es");
    installFetch(signedInRoutes());
    await renderApp({ route: "/items", language: "en" });
    expect(await screen.findByRole("heading", { level: 1, name: "Artículos" })).toBeInTheDocument();
  });

  test("the language sent to the API follows the switch", async () => {
    const { calls } = installFetch({ ...signedInRoutes(), "GET /api/things/": () => json(200, {}) });
    await renderApp({ route: "/items", language: "es" });
    await screen.findByRole("heading", { level: 1, name: "Artículos" });
    await act(async () => {
      await apiRequest("/api/things/");
    });
    expect(calls.find((c) => c.path === "/api/things/")?.headers.get("Accept-Language")).toBe("es");
  });

  type Screen = { name: string; route: string; routes: () => Record<string, never> | ReturnType<typeof signedInRoutes>; heading: Key };
  const screens: Screen[] = [
    { name: "login", route: "/login", routes: anonymousRoutes as Screen["routes"], heading: "auth.login_title" },
    { name: "forgot password", route: "/forgot-password", routes: anonymousRoutes as Screen["routes"], heading: "auth.reset_title" },
    { name: "reset confirm", route: "/reset-password#uid=a&token=b", routes: anonymousRoutes as Screen["routes"], heading: "auth.reset_confirm_title" },
    { name: "change password", route: "/change-password", routes: signedInRoutes, heading: "pw.title" },
    { name: "items placeholder", route: "/items", routes: signedInRoutes, heading: "nav.items" },
    { name: "not found", route: "/zzz", routes: signedInRoutes, heading: "state.not_found_title" },
  ];
  test.each(screens.flatMap((s) => [["en", s] as const, ["es", s] as const]))("%s: %s renders in its language", async (language, screenDef) => {
    installFetch(screenDef.routes());
    await renderApp({ route: screenDef.route, language });
    expect(await screen.findByRole("heading", { level: 1, name: copy(language, screenDef.heading) })).toBeInTheDocument();
    expect(document.documentElement.lang).toBe(language);
    await waitFor(() => {
      expect(document.title).toBe(`${copy(language, screenDef.heading)} \u00B7 ${copy(language, "app.name")}`);
    });
    expect(document.body.textContent).not.toContain("\u27E6"); // no missing key marker anywhere
  });

  test.each(["en", "es"] as const)("no-organisation and forbidden render in %s", async (language) => {
    installFetch(signedInRoutes(user({ state: "no_active_tenant", tenant: null, role: null, denial_reason: "user_inactive" })));
    await renderApp({ route: "/items", language });
    expect(await screen.findByRole("heading", { level: 1, name: copy(language, "tenant.none_title") })).toBeInTheDocument();
    expect(screen.getByText(copy(language, "tenant.reason.user_inactive"))).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("\u27E6");
  });
});

describe("tokens are never in web storage", () => {
  test("after boot and login nothing token-like is stored", async () => {
    installFetch({
      ...anonymousRoutes(),
      "POST /api/auth/login/": () => json(200, tokenBody("very-secret-access", user())),
    });
    await renderApp({ route: "/login" });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^Email/), "maria.perez@costanorte.example");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("heading", { level: 1, name: "Items" });
    const dump = JSON.stringify({ ...window.localStorage }) + JSON.stringify({ ...window.sessionStorage });
    expect(dump).not.toMatch(/secret|token|access|bearer/i);
    expect(dump).not.toContain("a-long-password");
    fireEvent.focus(document.body);
  });
});
