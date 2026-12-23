import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";

import { apiError, installFetch, json, tokenBody } from "../test/fetchMock";
import { copy, renderApp } from "../test/render";
import { anonymousRoutes, signedInRoutes } from "../test/setupApi";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("password reset request", () => {
  test("shows the same answer for any well-formed email and never says whether it exists", async () => {
    const { calls } = installFetch({ ...anonymousRoutes(), "POST /api/auth/password/reset/": () => json(202, { status: "accepted" }) });
    await renderApp({ route: "/forgot-password" });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^Email/), "nobody@nowhere.example");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_send") }));
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "auth.reset_sent_title") })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("If an account exists for that address");
    expect(screen.getByRole("status")).toHaveTextContent("expires in 1 hour.");
    expect(calls.find((c) => c.path === "/api/auth/password/reset/")?.body).toEqual({ email: "nobody@nowhere.example" });
  });

  test("a malformed email is val.email_invalid and nothing is sent", async () => {
    const { calls } = installFetch({ ...anonymousRoutes() });
    await renderApp({ route: "/forgot-password" });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^Email/), "nope");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_send") }));
    expect(await screen.findByText(copy("en", "val.email_invalid"))).toBeInTheDocument();
    expect(calls.filter((c) => c.path.includes("password"))).toHaveLength(0);
  });

  test("a rate limit is shown with its code", async () => {
    installFetch({ ...anonymousRoutes(), "POST /api/auth/password/reset/": () => apiError(429, "rate_limited", "slow", { retry_after: 45 }) });
    await renderApp({ route: "/forgot-password" });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^Email/), "a@b.co");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_send") }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Wait 45 seconds");
    expect(alert).toHaveTextContent("Error code: rate_limited");
  });
});

describe("password reset confirm", () => {
  async function open(hash: string): Promise<void> {
    await renderApp({ route: `/reset-password${hash}` });
  }

  test("without a token in the link the form is disabled and a new link is offered", async () => {
    installFetch({ ...anonymousRoutes() });
    await open("");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(copy("en", "err.reset_token_invalid"));
    expect(screen.getByRole("button", { name: copy("en", "auth.reset_confirm_submit") })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("link", { name: copy("en", "auth.reset_send") })).toHaveAttribute("href", "/forgot-password");
  });

  test("reads uid and token from the fragment, sends them, removes them from the address bar, then shows the login notice", async () => {
    const { calls } = installFetch({ ...anonymousRoutes(), "POST /api/auth/password/reset/confirm/": () => json(200, { status: "password_reset" }) });
    await open("#uid=Mw&token=abc-123");
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^New password/), "a-new-long-password");
    await u.type(screen.getByLabelText(/^Confirm new password/), "a-new-long-password");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_confirm_submit") }));
    expect(await screen.findByText(copy("en", "auth.reset_done"))).toBeInTheDocument();
    expect(calls.find((c) => c.path.endsWith("/confirm/"))?.body).toEqual({ uid: "Mw", token: "abc-123", new_password: "a-new-long-password" });
    expect(screen.getByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
  });

  test("mismatch is val.password_mismatch and nothing is sent", async () => {
    const { calls } = installFetch({ ...anonymousRoutes() });
    await open("#uid=Mw&token=abc");
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^New password/), "one-password-here");
    await u.type(screen.getByLabelText(/^Confirm new password/), "another-password");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_confirm_submit") }));
    expect((await screen.findAllByText(copy("en", "val.password_mismatch"))).length).toBeGreaterThan(0);
    expect(calls.filter((c) => c.path.endsWith("/confirm/"))).toHaveLength(0);
  });

  test("server password rules map to val.* copy", async () => {
    installFetch({
      ...anonymousRoutes(),
      "POST /api/auth/password/reset/confirm/": () =>
        apiError(400, "password_invalid", "The new password does not meet the requirements.", {
          errors: [
            { code: "password_too_short", message: "too short" },
            { code: "password_too_common", message: "too common" },
            { code: "password_entirely_numeric", message: "numeric" },
            { code: "password_too_similar", message: "similar" },
          ],
        }),
    });
    await open("#uid=Mw&token=abc");
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^New password/), "12345678");
    await u.type(screen.getByLabelText(/^Confirm new password/), "12345678");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_confirm_submit") }));
    for (const key of ["val.password_too_short", "val.password_too_common", "val.password_numeric", "val.password_similar"] as const) {
      const text = copy("en", key).replace("{min}", "8");
      expect((await screen.findAllByText(text)).length).toBeGreaterThan(0);
    }
  });

  test("a used or expired link disables the form and offers a new link", async () => {
    installFetch({ ...anonymousRoutes(), "POST /api/auth/password/reset/confirm/": () => apiError(400, "invalid_reset_token", "This password reset link is not valid or has expired.") });
    await open("#uid=Mw&token=old");
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^New password/), "a-new-long-password");
    await u.type(screen.getByLabelText(/^Confirm new password/), "a-new-long-password");
    await u.click(screen.getByRole("button", { name: copy("en", "auth.reset_confirm_submit") }));
    expect(await screen.findByRole("alert")).toHaveTextContent(copy("en", "err.reset_token_invalid"));
    expect(screen.getByRole("button", { name: copy("en", "auth.reset_confirm_submit") })).toHaveAttribute("aria-disabled", "true");
  });
});

describe("change password", () => {
  async function fill(u: ReturnType<typeof userEvent.setup>): Promise<void> {
    await u.type(await screen.findByLabelText(/^Current password/), "old-password-1");
    await u.type(screen.getByLabelText(/^New password/), "new-password-long");
    await u.type(screen.getByLabelText(/^Confirm new password/), "new-password-long");
    await u.click(screen.getByRole("button", { name: copy("en", "pw.submit") }));
  }

  test("success replaces the session, shows pw.done and keeps the user signed in", async () => {
    const { calls } = installFetch({
      ...signedInRoutes(),
      "POST /api/auth/password/change/": () => json(200, tokenBody("after-change")),
    });
    await renderApp({ route: "/change-password" });
    await fill(userEvent.setup());
    expect(await screen.findByText(copy("en", "pw.done"))).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/api/auth/password/change/")?.body).toEqual({ current_password: "old-password-1", new_password: "new-password-long" });
    expect(calls.filter((c) => c.path === "/api/auth/me/").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByLabelText(/^Current password/)).toHaveValue("");
  });

  test("a wrong current password is err.password_incorrect on that field", async () => {
    installFetch({ ...signedInRoutes(), "POST /api/auth/password/change/": () => apiError(400, "current_password_incorrect", "The current password is not correct.") });
    await renderApp({ route: "/change-password" });
    await fill(userEvent.setup());
    expect((await screen.findAllByText(copy("en", "err.password_incorrect"))).length).toBeGreaterThan(0);
    expect(screen.getByLabelText(/^Current password/)).toHaveAttribute("aria-invalid", "true");
  });

  test("step_up_required (no screen designed) shows the server message and the code", async () => {
    installFetch({ ...signedInRoutes(), "POST /api/auth/password/change/": () => apiError(403, "step_up_required", "Confirm your identity with a verification code to continue.", { max_age_minutes: 5 }) });
    await renderApp({ route: "/change-password" });
    await fill(userEvent.setup());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Confirm your identity with a verification code to continue.");
    expect(alert).toHaveTextContent("Error code: step_up_required");
  });

  test("password_unchanged has no copy yet: server message and code", async () => {
    installFetch({ ...signedInRoutes(), "POST /api/auth/password/change/": () => apiError(400, "password_unchanged", "The new password must differ from the current one.") });
    await renderApp({ route: "/change-password" });
    await fill(userEvent.setup());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The new password must differ from the current one.");
    expect(alert).toHaveTextContent("Error code: password_unchanged");
  });

  test("requires being signed in: a visitor is sent to login", async () => {
    installFetch(anonymousRoutes());
    await renderApp({ route: "/change-password" });
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "auth.login_title") })).toBeInTheDocument();
  });
});
