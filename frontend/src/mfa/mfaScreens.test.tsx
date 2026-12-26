import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { apiError, installFetch, json, mfaStatus, tokenBody, user, type Handler } from "../test/fetchMock";
import { copy, renderApp, type Key } from "../test/render";
import { anonymousRoutes, signedInRoutes } from "../test/setupApi";
import { clearEnrolmentLink } from "./linkToken";

const TOKEN = "one-time-token";
const SECRET = "JBSWY3DPEHPK3PXP";
const CODES = ["K7QF-2MXA-R4TN-5BWZ", "P3DS-W6HJ-27YC-QEVL"];
const pending = { status: "pending", secret: SECRET, otpauth_uri: `otpauth://totp/x?secret=${SECRET}`, issuer: "x" };
const stopped: Handler = () => apiError(401, "mfa_enrollment_required", "x", { challenge: "enrol-challenge", expires_in: 600 });
const BEGIN = "POST /api/auth/mfa/enroll/begin/";
const CONFIRM = "POST /api/auth/mfa/enroll/confirm/";
const LOGIN = "POST /api/auth/login/";
const STATUS = "GET /api/auth/mfa/status/";
const STEP_UP = "POST /api/auth/mfa/step-up/";
const REPLACE = "POST /api/auth/mfa/replace/begin/";
const REPLACE_CONFIRM = "POST /api/auth/mfa/replace/confirm/";

type User = ReturnType<typeof userEvent.setup>;

function openLink(token = TOKEN): void {
  window.history.pushState(null, "", `/mfa-setup#token=${token}`);
  window.dispatchEvent(new HashChangeEvent("hashchange"));
}

const heading = (key: Key, language: "en" | "es" = "en"): Promise<HTMLElement> =>
  screen.findByRole("heading", { level: 1, name: copy(language, key) });
const button = (key: Key): HTMLElement => screen.getByRole("button", { name: copy("en", key) });

async function signIn(u: User): Promise<void> {
  await heading("mfa.link_signin_title");
  await u.type(screen.getByLabelText(/^Email/), "maria.perez@costanorte.example");
  await u.type(screen.getByLabelText(/^Password/), "a-long-password");
  await waitFor(() => {
    expect(button("auth.submit")).not.toHaveAttribute("aria-disabled");
  });
  await u.click(button("auth.submit"));
}

async function typeCode(u: User, code = "123456"): Promise<void> {
  await u.click(screen.getByLabelText("Digit 1 of 6"));
  await u.keyboard(code);
}

async function stepUp(u: User): Promise<void> {
  const dialog = await screen.findByRole("alertdialog", { name: copy("en", "stepup.title") });
  await within(dialog).findByText(/stays valid for 5 minutes/);
  await u.type(within(dialog).getByLabelText(/^Code/), "123456");
  await u.click(within(dialog).getByRole("button", { name: copy("en", "stepup.submit") }));
}

beforeEach(() => {
  clearEnrolmentLink();
  window.history.replaceState(null, "", "/");
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("one-time link", () => {
  test("a required member signs in, sets up the app and saves the codes", async () => {
    openLink();
    const { calls } = installFetch({
      ...signedInRoutes(),
      ...anonymousRoutes(),
      [LOGIN]: stopped,
      [BEGIN]: () => json(200, pending),
      [CONFIRM]: () => json(200, { status: "enabled", recovery_codes: CODES, ...tokenBody("enrolled", user()) }),
    });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await heading("mfa.enrol_title");
    expect(screen.queryByLabelText(/^Password/)).not.toBeInTheDocument();
    await u.click(button("mfa.enrol_start"));

    expect(await heading("mfa.scan_title")).toHaveFocus();
    expect(screen.getByRole("img", { name: copy("en", "mfa.qr_alt") })).toBeInTheDocument();
    expect(screen.getByText("JBSW Y3DP EHPK 3PXP")).toBeInTheDocument();
    await u.click(button("common.next"));
    await heading("mfa.confirm_title");
    expect(screen.getByLabelText("Digit 1 of 6")).toHaveFocus();
    await typeCode(u); // the sixth digit submits

    await heading("mfa.codes_title");
    expect(screen.getByText(CODES[0] as string)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(SECRET);
    await u.click(button("mfa.codes_continue"));
    expect(screen.getByText(copy("en", "mfa.codes_saved_required"))).toBeInTheDocument();
    await u.click(screen.getByLabelText(copy("en", "mfa.codes_saved")));
    await u.click(button("mfa.codes_continue"));
    await heading("nav.items");

    const begin = calls.find((c) => c.path.endsWith("/enroll/begin/"));
    const confirm = calls.filter((c) => c.path.endsWith("/enroll/confirm/"));
    expect(begin?.body).toEqual({ enrolment_link: TOKEN });
    expect(begin?.headers.get("Authorization")).toBe("Bearer enrol-challenge");
    expect(confirm).toHaveLength(1);
    expect(confirm[0]?.body).toEqual({ code: "123456" });
    expect(confirm[0]?.headers.get("Authorization")).toBe("Bearer enrol-challenge");
    expect(calls.every((c) => !c.path.includes(TOKEN))).toBe(true);
    expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toMatch(/one-time-token|JBSW|K7QF/);
  });

  test("where two-step is optional, setup continues after sign-in with the password and the link", async () => {
    openLink();
    const { calls } = installFetch({
      ...signedInRoutes(),
      ...anonymousRoutes(),
      [LOGIN]: () => json(200, tokenBody("session", user({ role: "buyer" }))),
      [BEGIN]: [() => apiError(400, "current_password_incorrect"), () => json(200, pending)],
      [CONFIRM]: () => json(200, { status: "enabled", recovery_codes: CODES }),
    });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await heading("mfa.enrol_title");
    await u.type(screen.getByLabelText(/^Password/), "wrong");
    await u.click(button("mfa.enrol_start"));
    expect(await screen.findByText(copy("en", "err.password_incorrect"))).toBeInTheDocument();
    expect(screen.getByLabelText(/^Password/)).toHaveValue("");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    const last = calls.filter((c) => c.path.endsWith("/enroll/begin/")).at(-1);
    expect(last?.body).toEqual({ password: "a-long-password", enrolment_link: TOKEN });
    expect(last?.headers.get("Authorization")).toBe("Bearer session");
  });

  test("it is a fresh sign-in even when someone is signed in on this browser", async () => {
    openLink();
    installFetch(signedInRoutes());
    await renderApp({ route: "/mfa-setup" });
    await heading("mfa.link_signin_title");
    expect(screen.queryByText(/maria\.perez/)).not.toBeInTheDocument();
  });

  test("a member who already has two-step verification just verifies", async () => {
    openLink();
    installFetch({
      ...signedInRoutes(),
      ...anonymousRoutes(),
      [LOGIN]: () => apiError(401, "mfa_required", "x", { challenge: "verify-challenge", expires_in: 300 }),
      "POST /api/auth/mfa/verify/": () => json(200, tokenBody("verified", user())),
    });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await u.type(await screen.findByLabelText(/^Code/), "123456");
    await u.click(button("mfa.verify"));
    await heading("nav.items");
  });

  test.each(["/login", "/mfa-setup"])("Back does nothing while a sign-in code is checked (%s)", async (route) => {
    openLink();
    let answer: (response: Response) => void = () => undefined;
    installFetch({
      ...signedInRoutes(),
      ...anonymousRoutes(),
      [LOGIN]: () => apiError(401, "mfa_required", "x", { challenge: "verify-challenge", expires_in: 300 }),
      "POST /api/auth/mfa/verify/": () => new Promise<Response>((resolve) => { answer = resolve; }),
    });
    await renderApp({ route });
    const u = userEvent.setup();
    await u.type(await screen.findByLabelText(/^Email/), "maria.perez@costanorte.example");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("auth.submit"));
    const code = await screen.findByLabelText(/^Code/);
    await u.type(code, "123456");
    await u.click(button("mfa.verify"));
    await u.click(button("auth.back_to_login"));
    expect(code).toBeInTheDocument();
    answer(json(200, tokenBody("verified", user())));
    await heading("nav.items");
  });

  test.each(["begin", "confirm"])("a link that does not work at %s has one message and one way out", async (when) => {
    openLink();
    const bad: Handler = () => apiError(400, "mfa_enrolment_link_invalid");
    installFetch({
      ...anonymousRoutes(),
      [LOGIN]: stopped,
      [BEGIN]: when === "begin" ? bad : () => json(200, pending),
      [CONFIRM]: bad,
    });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await heading("mfa.enrol_title");
    await u.click(button("mfa.enrol_start"));
    if (when === "confirm") {
      await heading("mfa.scan_title");
      await u.click(button("common.next"));
      await typeCode(u);
    }
    expect(await heading("mfa.link_invalid_title")).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent("Error code: mfa_enrolment_link_invalid");
    expect(document.body).not.toHaveTextContent(SECRET);
    await u.click(button("mfa.back_to_signin"));
    await heading("auth.login_title");
  });

  test("a wrong code empties the boxes, gives the clock hint and can be tried again", async () => {
    openLink();
    installFetch({
      ...anonymousRoutes(),
      [LOGIN]: stopped,
      [BEGIN]: () => json(200, pending),
      [CONFIRM]: [() => apiError(400, "invalid_mfa_code"), () => apiError(429, "account_locked", "x", { retry_after: 900 })],
    });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await heading("mfa.enrol_title");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    await u.click(button("common.next"));
    await typeCode(u, "111111");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Error code: invalid_mfa_code");
    expect(alert).toHaveTextContent(copy("en", "mfa.clock_hint"));
    expect(screen.getByLabelText("Digit 1 of 6")).toHaveValue("");
    await typeCode(u, "222222");
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Error code: account_locked");
    });
    expect(screen.getByRole("alert")).toHaveTextContent(copy("en", "mfa.lockout_note"));
    expect(screen.getByLabelText("Digit 1 of 6")).toBeDisabled();
  });

  // The API answers `token_invalid` for an expired challenge on the enrolment endpoints.
  test.each([
    ["begin", "token_invalid"],
    ["confirm", "token_invalid"],
    ["confirm", "mfa_challenge_expired"],
  ])("a sign-in step that is over at %s (%s) starts again with the same link", async (when, code) => {
    openLink();
    const over: Handler = () => apiError(401, code);
    const { calls } = installFetch({
      ...anonymousRoutes(),
      [LOGIN]: stopped,
      [BEGIN]: when === "begin" ? [over, () => json(200, pending)] : () => json(200, pending),
      [CONFIRM]: over,
    });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await heading("mfa.enrol_title");
    await u.click(button("mfa.enrol_start"));
    if (when === "confirm") {
      await heading("mfa.scan_title");
      await u.click(button("common.next"));
      await typeCode(u);
    }
    expect(await screen.findByText("Error code: mfa_challenge_expired")).toBeInTheDocument();
    await u.click(button("state.session_expired_cta"));
    await signIn(u);
    await heading("mfa.enrol_title");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    expect(calls.at(-1)?.body).toEqual({ enrolment_link: TOKEN });
  });

  test("without a token the page is just the login page, and leaving forgets the token", async () => {
    installFetch(anonymousRoutes());
    const view = await renderApp({ route: "/mfa-setup" });
    await heading("auth.login_title");
    view.unmount();
    openLink();
    await renderApp({ route: "/login" });
    await heading("auth.login_title");
    const { getEnrolmentLink } = await import("./linkToken");
    expect(getEnrolmentLink()).toBeNull();
  });

  test("another link opened in the same tab starts the page again", async () => {
    openLink();
    installFetch({ ...anonymousRoutes(), [LOGIN]: stopped });
    await renderApp({ route: "/mfa-setup" });
    await signIn(userEvent.setup());
    await heading("mfa.enrol_title");
    act(() => {
      openLink("second-token");
    });
    await heading("mfa.link_signin_title");
    expect(screen.getByLabelText(/^Email/)).toHaveValue("");
  });

  test("Spanish", async () => {
    openLink();
    installFetch(anonymousRoutes());
    await renderApp({ route: "/mfa-setup", language: "es" });
    await heading("mfa.link_signin_title", "es");
  });
});

describe("account security", () => {
  test("replacing asks for a step-up and the password, then shows the new codes", async () => {
    const { calls } = installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus({ required: true, required_reason: "role_admin" })),
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      [REPLACE]: () => json(200, { ...pending, expires_in: 900 }),
      [REPLACE_CONFIRM]: () => json(200, { status: "replaced", recovery_codes: CODES }),
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    expect(await screen.findByText(copy("en", "security.required_reason.role_admin"))).toBeInTheDocument();
    expect(screen.getByText("Error code: mfa_required_by_policy")).toBeInTheDocument(); // cannot turn off
    expect(screen.queryByRole("button", { name: copy("en", "security.disable") })).not.toBeInTheDocument();
    await u.click(button("security.replace"));
    await stepUp(u);
    await heading("mfa.replace_title");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    expect(screen.getByText(/You have 15 minutes/)).toBeInTheDocument();
    expect(button("mfa.replace_cancel")).toBeInTheDocument();
    await u.click(button("common.next"));
    await typeCode(u);
    await heading("mfa.codes_title");
    expect(screen.getByText(copy("en", "mfa.replace_done"))).toBeInTheDocument();
    await u.click(screen.getByLabelText(copy("en", "mfa.codes_saved")));
    await u.click(button("mfa.codes_continue"));
    await heading("security.title");
    expect(document.body).not.toHaveTextContent(CODES[0] as string);
    expect(calls.find((c) => c.path.endsWith("/replace/begin/"))?.body).toEqual({ password: "a-long-password" });
  });

  test("a stale proof on the replace page opens the step-up and then goes on with the same password", async () => {
    const { calls } = installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus()),
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      [REPLACE]: [() => apiError(403, "step_up_required"), () => json(200, { ...pending, expires_in: 900 })],
    });
    await renderApp({ route: "/account/security/replace" });
    const u = userEvent.setup();
    await heading("mfa.replace_title");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("mfa.enrol_start"));
    await stepUp(u);
    await heading("mfa.scan_title");
    expect(calls.filter((c) => c.path.endsWith("/replace/begin/")).map((c) => c.body)).toEqual([
      { password: "a-long-password" },
      { password: "a-long-password" },
    ]);
  });

  test("a replacement that ran out of time starts again", async () => {
    installFetch({
      ...signedInRoutes(),
      [REPLACE]: () => json(200, { ...pending, expires_in: 900 }),
      [REPLACE_CONFIRM]: () => apiError(409, "mfa_no_pending_replacement"),
    });
    await renderApp({ route: "/account/security/replace" });
    const u = userEvent.setup();
    await heading("mfa.replace_title");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    await u.click(button("common.next"));
    await typeCode(u);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your current app still works.");
    await u.click(button("mfa.replace_restart"));
    expect(await screen.findByLabelText(/^Password/)).toHaveValue("");
  });

  test("a wrong step-up code stays in the dialog and does nothing else", async () => {
    installFetch({ ...signedInRoutes(), [STATUS]: () => json(200, mfaStatus()), [STEP_UP]: () => apiError(400, "invalid_mfa_code") });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.regenerate") }));
    await stepUp(u);
    const dialog = screen.getByRole("alertdialog");
    expect(await within(dialog).findByText(copy("en", "err.invalid_mfa_code"))).toBeInTheDocument();
    expect(within(dialog).getByText(copy("en", "mfa.clock_hint"))).toBeInTheDocument();
    await u.click(within(dialog).getByRole("button", { name: copy("en", "common.cancel") }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  test("new recovery codes after a step-up, and the low warning", async () => {
    installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus({ recovery_codes_remaining: 2 })),
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      "POST /api/auth/mfa/recovery-codes/regenerate/": () => json(200, { recovery_codes: CODES }),
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    expect(await screen.findByText(/Only 2 recovery codes are left/)).toBeInTheDocument();
    await u.click(button("security.regenerate"));
    await stepUp(u);
    expect(await screen.findByText(CODES[1] as string)).toBeInTheDocument();
  });

  test("new codes stay on screen when the status cannot be reloaded, and are cleared before the next set", async () => {
    installFetch({
      ...signedInRoutes(),
      // page, step-up dialog, reload after the codes, second dialog
      [STATUS]: [() => json(200, mfaStatus()), () => json(200, mfaStatus()), () => apiError(500, "server_error"), () => json(200, mfaStatus())],
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      "POST /api/auth/mfa/recovery-codes/regenerate/": [() => json(200, { recovery_codes: CODES }), () => apiError(500, "server_error")],
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.regenerate") }));
    await stepUp(u);
    expect(await screen.findByText("Error code: server_error")).toBeInTheDocument();
    expect(screen.getByText(CODES[0] as string)).toBeInTheDocument();
    await u.click(button("security.regenerate"));
    await stepUp(u);
    await waitFor(() => {
      expect(screen.queryByText(CODES[0] as string)).not.toBeInTheDocument();
    });
  });

  test.each(["Cancel", "Escape"])("a step-up closed with %s while its code is checked does nothing", async (how) => {
    let answer: (response: Response) => void = () => undefined;
    const { count } = installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus()),
      [STEP_UP]: () => new Promise<Response>((resolve) => { answer = resolve; }),
      "POST /api/auth/mfa/recovery-codes/regenerate/": () => json(200, { recovery_codes: CODES }),
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.regenerate") }));
    await stepUp(u);
    const dialog = screen.getByRole("alertdialog");
    if (how === "Cancel") {
      await u.click(within(dialog).getByRole("button", { name: copy("en", "common.cancel") }));
    } else {
      fireEvent(dialog, new Event("cancel", { cancelable: true })); // what the browser sends for Esc
    }
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    await act(async () => {
      answer(json(200, { status: "verified", max_age_minutes: 5 }));
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(count(STEP_UP)).toBe(1);
    expect(count("POST /api/auth/mfa/recovery-codes/regenerate/")).toBe(0);
  });

  test("a replacement cannot be cancelled while its code is checked, so the new codes are never lost", async () => {
    let answer: (response: Response) => void = () => undefined;
    installFetch({
      ...signedInRoutes(),
      [REPLACE]: () => json(200, { ...pending, expires_in: 900 }),
      [REPLACE_CONFIRM]: () => new Promise<Response>((resolve) => { answer = resolve; }),
    });
    await renderApp({ route: "/account/security/replace" });
    const u = userEvent.setup();
    await heading("mfa.replace_title");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    await u.click(button("common.next"));
    await typeCode(u);
    expect(button("mfa.replace_cancel")).toHaveAttribute("aria-disabled", "true");
    await u.click(button("mfa.replace_cancel"));
    await u.click(button("common.back"));
    answer(json(200, { status: "replaced", recovery_codes: CODES }));
    await heading("mfa.codes_title");
    expect(screen.getByText(CODES[0] as string)).toBeInTheDocument();
  });

  test("turning off cannot be cancelled while the request runs, by Cancel or Escape", async () => {
    let answer: (response: Response) => void = () => undefined;
    installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus()),
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      "POST /api/auth/mfa/disable/": () => new Promise<Response>((resolve) => { answer = resolve; }),
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.disable") }));
    await stepUp(u);
    const dialog = await screen.findByRole("alertdialog", { name: copy("en", "security.disable_title") });
    await u.click(within(dialog).getByRole("button", { name: copy("en", "security.disable") }));
    const cancel = within(dialog).getByRole("button", { name: copy("en", "common.cancel") });
    expect(cancel).toHaveAttribute("aria-disabled", "true");
    await u.click(cancel);
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    expect(dialog).toBeInTheDocument();
    answer(apiError(500, "server_error"));
    expect(await within(dialog).findByText("Error code: server_error")).toBeInTheDocument();
    await u.click(cancel); // the answer is in: Cancel works again
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  test("a proof that went stale before the action asks again", async () => {
    installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus()),
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      "POST /api/auth/mfa/recovery-codes/regenerate/": [() => apiError(403, "step_up_required"), () => json(200, { recovery_codes: CODES })],
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.regenerate") }));
    await stepUp(u);
    await stepUp(u);
    expect(await screen.findByText(CODES[0] as string)).toBeInTheDocument();
  });

  test("turning off needs a step-up and a confirmation", async () => {
    const { count } = installFetch({
      ...signedInRoutes(user({ role: "buyer" })),
      [STATUS]: [() => json(200, mfaStatus()), () => json(200, mfaStatus()), () => json(200, mfaStatus({ enabled: false }))],
      [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
      "POST /api/auth/mfa/disable/": () => json(200, { status: "disabled" }),
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.disable") }));
    await stepUp(u);
    const dialog = await screen.findByRole("alertdialog", { name: copy("en", "security.disable_title") });
    expect(count("POST /api/auth/mfa/disable/")).toBe(0);
    await u.click(within(dialog).getByRole("button", { name: copy("en", "security.disable") }));
    expect(await screen.findByRole("button", { name: copy("en", "security.enrol") })).toBeInTheDocument();
    expect(count("POST /api/auth/mfa/disable/")).toBe(1);
  });

  test("setup by choice shows link_required when the API asks for a link", async () => {
    installFetch({
      ...signedInRoutes(),
      [STATUS]: () => json(200, mfaStatus({ enabled: false })),
      [BEGIN]: () => apiError(403, "mfa_enrolment_link_required"),
    });
    await renderApp({ route: "/account/security" });
    const u = userEvent.setup();
    await u.click(await screen.findByRole("button", { name: copy("en", "security.enrol") }));
    await heading("mfa.enrol_title");
    await u.type(screen.getByLabelText(/^Password/), "a-long-password");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.link_required_title");
  });

  test("a status that cannot be loaded is an error, not 'Off'", async () => {
    installFetch({ ...signedInRoutes(), [STATUS]: () => apiError(500, "server_error") });
    await renderApp({ route: "/account/security" });
    expect(await screen.findByText("Error code: server_error")).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "security.status_off"))).not.toBeInTheDocument();
  });
});

describe("six digit boxes and copying", () => {
  async function confirmStep(confirm: Handler): Promise<User> {
    openLink();
    installFetch({ ...signedInRoutes(), ...anonymousRoutes(), [LOGIN]: stopped, [BEGIN]: () => json(200, pending), [CONFIRM]: confirm });
    await renderApp({ route: "/mfa-setup" });
    const u = userEvent.setup();
    await signIn(u);
    await heading("mfa.enrol_title");
    await u.click(button("mfa.enrol_start"));
    await heading("mfa.scan_title");
    return u;
  }

  test("paste fills and submits; Backspace and arrows move", async () => {
    let sent: unknown;
    const u = await confirmStep((call) => {
      sent = call.body;
      return json(200, { status: "enabled", recovery_codes: CODES, ...tokenBody("t", user()) });
    });
    await u.click(button("common.next"));
    await typeCode(u, "12");
    expect(screen.getByLabelText("Digit 3 of 6")).toHaveFocus();
    await u.keyboard("{Backspace}");
    expect(screen.getByLabelText("Digit 2 of 6")).toHaveFocus();
    expect(screen.getByLabelText("Digit 2 of 6")).toHaveValue("");
    await u.keyboard("{ArrowLeft}");
    expect(screen.getByLabelText("Digit 1 of 6")).toHaveFocus();
    await u.paste("987 654");
    await heading("mfa.codes_title");
    expect(sent).toEqual({ code: "987654" });
  });

  test("it says Copied only when the browser copied", async () => {
    const u = await confirmStep(() => apiError(500, "server_error"));
    const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied"));
    await u.click(button("mfa.copy_secret"));
    expect(screen.queryByText(copy("en", "mfa.copied"))).not.toBeInTheDocument();
    write.mockResolvedValueOnce(undefined);
    await u.click(button("mfa.copy_secret"));
    expect(await screen.findByText(copy("en", "mfa.copied"))).toBeInTheDocument();
    expect(write).toHaveBeenLastCalledWith(SECRET);
  });
});
