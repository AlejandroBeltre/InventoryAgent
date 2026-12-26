import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";

import { apiError, installFetch, json, tokenBody, user } from "../test/fetchMock";
import { copy, renderApp } from "../test/render";
import { anonymousRoutes, signedInRoutes } from "../test/setupApi";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function fillAndSubmit(u: ReturnType<typeof userEvent.setup>, email = "maria.perez@costanorte.example", password = "a-long-password"): Promise<void> {
  await u.type(await screen.findByLabelText(/^Email/), email);
  await u.type(screen.getByLabelText(/^Password/), password);
  await u.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("login screen", () => {
  test("shows the design: heading, labelled fields, centered actions, eye toggle with constant label", async () => {
    installFetch(anonymousRoutes());
    await renderApp({ route: "/login" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
    expect(screen.getByLabelText(/^Email/)).toHaveFocus();
    const password = screen.getByLabelText(/^Password/);
    expect(password).toHaveAttribute("type", "password");
    expect(password).toHaveAttribute("autocomplete", "current-password");
    const toggle = screen.getByRole("button", { name: copy("en", "a11y.show_password") });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(toggle.querySelector(".mi")?.textContent).toBe("visibility");
    await userEvent.setup().click(toggle);
    expect(password).toHaveAttribute("type", "text");
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(toggle).toHaveAttribute("aria-label", copy("en", "a11y.show_password"));
    expect(toggle).toHaveAttribute("title", copy("en", "a11y.hide_password"));
    expect(toggle.querySelector(".mi")?.textContent).toBe("visibility_off");
    expect(screen.getByRole("link", { name: copy("en", "auth.forgot") })).toHaveAttribute("href", "/forgot-password");
  });

  test("empty fields show the localised summary and field errors, and send nothing", async () => {
    const { calls } = installFetch(anonymousRoutes());
    await renderApp({ route: "/login" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: "Sign in" }));
    const summary = await screen.findByRole("alert", { name: copy("en", "a11y.error_summary") });
    expect(summary).toHaveTextContent("Fix 2 errors before saving");
    expect(summary).toHaveFocus();
    expect(screen.getByLabelText(/^Email/)).toHaveAttribute("aria-invalid", "true");
    expect(calls.filter((c) => c.path === "/api/auth/login/")).toHaveLength(0);
  });

  test("a malformed email is val.email_invalid", async () => {
    installFetch(anonymousRoutes());
    await renderApp({ route: "/login" });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^Email/), "not-an-email");
    await u.type(screen.getByLabelText(/^Password/), "x");
    await u.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findAllByText(copy("en", "val.email_invalid"))).not.toHaveLength(0);
  });

  test("success: signs in, lands on Items, shows the organisation, keeps tokens out of storage", async () => {
    const me = user();
    const { calls } = installFetch({
      ...anonymousRoutes(),
      "POST /api/auth/login/": () => json(200, tokenBody("login-access-token", me)),
    });
    await renderApp({ route: "/login" });
    await fillAndSubmit(userEvent.setup());
    expect(await screen.findByRole("heading", { level: 1, name: "Items" })).toBeInTheDocument();
    expect(screen.getByText("Distribuidora Costa Norte")).toBeInTheDocument();
    const login = calls.find((c) => c.path === "/api/auth/login/");
    expect(login?.body).toEqual({ email: "maria.perez@costanorte.example", password: "a-long-password" });
    expect(login?.headers.has("Authorization")).toBe(false);
    for (const store of [window.localStorage, window.sessionStorage]) {
      expect(JSON.stringify({ ...store })).not.toContain("login-access-token");
    }
    expect(document.cookie).toBe("");
  });

  test("redirects back to the page the visitor wanted", async () => {
    installFetch({ ...anonymousRoutes(), "POST /api/auth/login/": () => json(200, tokenBody("t", user())) });
    await renderApp({ route: "/purchases" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
    await fillAndSubmit(userEvent.setup());
    expect(await screen.findByRole("heading", { level: 1, name: "Purchases" })).toBeInTheDocument();
  });

  test("a user without an organisation goes to the no-organisation state", async () => {
    const me = user({ state: "no_active_tenant", tenant: null, role: null, denial_reason: "membership_inactive" });
    installFetch({ ...anonymousRoutes(), "POST /api/auth/login/": () => json(200, tokenBody("t", me)) });
    await renderApp({ route: "/login" });
    await fillAndSubmit(userEvent.setup());
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "tenant.none_title") })).toBeInTheDocument();
    expect(screen.getByText(copy("en", "tenant.reason.membership_inactive"))).toBeInTheDocument();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.getByRole("link", { name: copy("en", "user.change_password") })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: copy("en", "user.logout") })).toBeInTheDocument();
  });

  describe("errors by backend code", () => {
    async function failWith(response: () => Response): Promise<ReturnType<typeof userEvent.setup>> {
      installFetch({ ...anonymousRoutes(), "POST /api/auth/login/": response });
      await renderApp({ route: "/login" });
      const u = userEvent.setup();
      await fillAndSubmit(u);
      return u;
    }

    test("invalid_credentials: generic message with the code, password cleared, focus on the alert", async () => {
      await failWith(() => apiError(401, "invalid_credentials", "The email or password is not correct."));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(copy("en", "err.login_failed"));
      expect(alert).toHaveTextContent("Error code: invalid_credentials");
      expect(alert).toHaveFocus();
      expect(screen.getByLabelText(/^Password/)).toHaveValue("");
    });

    test("account_locked: minutes from retry_after, button aria-disabled until the wait is over", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const u = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      installFetch({ ...anonymousRoutes(), "POST /api/auth/login/": () => apiError(429, "account_locked", "locked", { retry_after: 120 }) });
      await renderApp({ route: "/login" });
      await fillAndSubmit(u);
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("Sign-in is paused for 2 minutes");
      expect(alert).toHaveTextContent("Error code: account_locked");
      const button = screen.getByRole("button", { name: "Sign in" });
      expect(button).toHaveAttribute("aria-disabled", "true");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      expect(screen.getByRole("alert")).toHaveTextContent("Sign-in is paused for 1 minute.");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getByRole("button", { name: "Sign in" })).not.toHaveAttribute("aria-disabled");
    });

    test("rate_limited: seconds countdown from the Retry-After header", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const u = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      installFetch({
        ...anonymousRoutes(),
        "POST /api/auth/login/": () =>
          new Response(JSON.stringify({ code: "rate_limited", detail: "slow" }), { status: 429, headers: { "Retry-After": "30" } }),
      });
      await renderApp({ route: "/login" });
      await fillAndSubmit(u);
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("Wait 30 seconds and try again.");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(screen.getByRole("alert")).toHaveTextContent(/Wait (19|20) seconds/);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(25_000);
      });
      expect(screen.queryByRole("alert")).toBeNull();
    });

    test("an unknown code shows the server message verbatim and the code", async () => {
      await failWith(() => apiError(403, "origin_not_allowed", "This request is not allowed from this origin."));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("This request is not allowed from this origin.");
      expect(alert).toHaveTextContent("Error code: origin_not_allowed");
    });

    test("a server error shows err.server_error with code", async () => {
      await failWith(() => new Response("oops", { status: 500 }));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(copy("en", "err.server_error"));
      expect(alert).toHaveTextContent("Error code: server_error");
    });

    test("offline: the network error is shown with its code", async () => {
      installFetch(anonymousRoutes());
      await renderApp({ route: "/login" });
      vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
      await fillAndSubmit(userEvent.setup());
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(copy("en", "err.network_error"));
      expect(alert).toHaveTextContent("Error code: network_error");
      expect(screen.getByRole("status")).toHaveTextContent(copy("en", "state.offline"));
    });
  });

  describe("MFA placeholder step", () => {
    const challenge = { challenge: "chal.token", expires_in: 300 };

    test("mfa_required shows the code step, trims the code and signs in", async () => {
      const { calls } = installFetch({
        ...anonymousRoutes(),
        "POST /api/auth/login/": () => apiError(401, "mfa_required", "A verification code is required.", challenge),
        "POST /api/auth/mfa/verify/": () => json(200, tokenBody("mfa-access", user())),
      });
      await renderApp({ route: "/login" });
      const u = userEvent.setup();
      await fillAndSubmit(u);
      expect(await screen.findByRole("heading", { level: 1, name: copy("en", "mfa.title") })).toBeInTheDocument();
      await u.type(screen.getByLabelText(/^Code/), "  123456 ");
      await u.click(screen.getByRole("button", { name: copy("en", "mfa.verify") }));
      expect(await screen.findByRole("heading", { level: 1, name: "Items" })).toBeInTheDocument();
      expect(calls.find((c) => c.path === "/api/auth/mfa/verify/")?.body).toEqual({ challenge: "chal.token", code: "123456" });
    });

    test("a wrong code is err.invalid_mfa_code on the field", async () => {
      installFetch({
        ...anonymousRoutes(),
        "POST /api/auth/login/": () => apiError(401, "mfa_required", "x", challenge),
        "POST /api/auth/mfa/verify/": () => apiError(401, "invalid_mfa_code", "The verification code is not correct."),
      });
      await renderApp({ route: "/login" });
      const u = userEvent.setup();
      await fillAndSubmit(u);
      await u.type(await screen.findByLabelText(/^Code/), "000000");
      await u.click(screen.getByRole("button", { name: copy("en", "mfa.verify") }));
      expect(await screen.findByText(copy("en", "err.invalid_mfa_code"))).toBeInTheDocument();
      expect(screen.getByLabelText(/^Code/)).toHaveAttribute("aria-invalid", "true");
    });

    test("an expired challenge shows the server message and code, and Back returns to the credentials", async () => {
      installFetch({
        ...anonymousRoutes(),
        "POST /api/auth/login/": () => apiError(401, "mfa_required", "x", challenge),
        "POST /api/auth/mfa/verify/": () => apiError(401, "mfa_challenge_expired", "This sign-in step has expired. Sign in again."),
      });
      await renderApp({ route: "/login" });
      const u = userEvent.setup();
      await fillAndSubmit(u);
      await u.type(await screen.findByLabelText(/^Code/), "123456");
      await u.click(screen.getByRole("button", { name: copy("en", "mfa.verify") }));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent("This sign-in step has expired. Sign in again.");
      expect(alert).toHaveTextContent("Error code: mfa_challenge_expired");
      await u.click(screen.getByRole("button", { name: copy("en", "auth.back_to_login") }));
      expect(await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
    });

    test("mfa_enrollment_required explains that a one-time link is needed, and shows no setup", async () => {
      installFetch({
        ...anonymousRoutes(),
        "POST /api/auth/login/": () => apiError(401, "mfa_enrollment_required", "x", challenge),
      });
      await renderApp({ route: "/login" });
      const u = userEvent.setup();
      await fillAndSubmit(u);
      expect(await screen.findByRole("heading", { level: 1, name: copy("en", "mfa.link_required_title") })).toHaveFocus();
      expect(screen.getByRole("alert")).toHaveTextContent("Error code: mfa_enrolment_link_required");
      await u.click(screen.getByRole("button", { name: copy("en", "mfa.back_to_signin") }));
      expect(await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
    });
  });

  test("an already signed-in visitor on /login is sent to Items", async () => {
    installFetch(signedInRoutes());
    await renderApp({ route: "/login" });
    expect(await screen.findByRole("heading", { level: 1, name: "Items" })).toBeInTheDocument();
  });
});

describe("logout", () => {
  test("logs out through the API, clears memory and shows the signed-out notice on login", async () => {
    const { calls } = installFetch({
      ...signedInRoutes(),
      "POST /api/auth/token/logout/": () => json(200, { status: "logged_out" }),
    });
    await renderApp({ route: "/items" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: new RegExp(copy("en", "user.menu")) }));
    await u.click(screen.getByRole("menuitem", { name: copy("en", "user.logout") }));
    const notice = await screen.findByText(copy("en", "auth.logged_out_notice"));
    expect(within(notice.closest(".banner") as HTMLElement).getByRole("heading", { level: 3 })).toBeInTheDocument();
    expect(calls.some((c) => c.path === "/api/auth/token/logout/" && c.headers.get("Authorization") === "Bearer boot-access")).toBe(true);
    expect(screen.getByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
  });

  test("when the server cannot be reached the user is told, not silently signed out", async () => {
    installFetch({ ...signedInRoutes() });
    await renderApp({ route: "/items" });
    await screen.findByRole("heading", { level: 1, name: "Items" });
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    const u = userEvent.setup();
    await u.click(screen.getByRole("button", { name: new RegExp(copy("en", "user.menu")) }));
    await u.click(screen.getByRole("menuitem", { name: copy("en", "user.logout") }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
    });
    expect(screen.getByText("Error code: network_error")).toBeInTheDocument();
  });
});
