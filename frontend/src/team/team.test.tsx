import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";

import { refreshAccessToken } from "../api/client";
import { setOnline } from "../api/connectivity";
import type { Member, Role } from "../api/types";
import type { Language } from "../i18n/language";
import { apiError, installFetch, json, mfaStatus, tokenBody, userWithRole, type Handler } from "../test/fetchMock";
import { copy, renderApp, type Key } from "../test/render";
import { signedInRoutes } from "../test/setupApi";

afterEach(() => {
  vi.unstubAllGlobals();
});

type User = ReturnType<typeof userEvent.setup>;

const member = (id: number, name: string, more: Partial<Member> = {}): Member => ({
  id,
  email: `${name}@costanorte.example`,
  role: "buyer",
  is_active: true,
  is_self: false,
  two_step: "off",
  two_step_required: false,
  link_expires_at: null,
  ...more,
});
const MARIA = member(1, "maria", { role: "admin", two_step: "on", two_step_required: true, is_self: true });
const JOSE = member(2, "jose", { role: "approver", two_step: "on", two_step_required: true });
const ANA = member(3, "ana", { role: "approver", two_step_required: true });
const LUIS = member(4, "luis", { role: "approver", two_step_required: true, link_expires_at: "2026-12-27T18:30:00Z" });
const CARLA = member(5, "carla");
const PEDRO = member(6, "pedro", { two_step: "pending" });
const ROSA = member(7, "rosa", { role: "viewer", is_active: false, two_step_required: true });
const ALL = [MARIA, JOSE, ANA, LUIS, CARLA, PEDRO, ROSA];

const LIST = "GET /api/members/";
const STATUS = "GET /api/auth/mfa/status/";
const STEP_UP = "POST /api/auth/mfa/step-up/";
const LINK_ANA = "POST /api/members/3/mfa/enrolment-link/";
const RESET_JOSE = "POST /api/members/2/mfa/reset/";
const URL = "https://app.example.com/mfa-setup#token=secret-token";
const page = (rows: Member[], count = rows.length): Response => json(200, { count, next: null, previous: null, results: rows });
const issued = (): Response => json(200, { status: "issued", enrolment_url: URL, expires_at: "2026-12-27T19:00:00Z" });
const proof = (fresh: boolean): Handler => () => json(200, mfaStatus({ step_up: { fresh, max_age_minutes: 5 } }));

function api(routes: Record<string, Handler | Handler[]> = {}, role: Role = "admin"): ReturnType<typeof installFetch> {
  return installFetch({
    ...signedInRoutes(userWithRole(role)),
    [LIST]: () => page(ALL),
    [STATUS]: proof(true),
    [STEP_UP]: () => json(200, { status: "verified", max_age_minutes: 5 }),
    ...routes,
  });
}
async function open(route = "/team", language: Language = "en"): Promise<User> {
  await renderApp({ route, language });
  return userEvent.setup();
}
const row = async (who: Member): Promise<HTMLElement> => (await screen.findByText(who.email)).closest("tr") as HTMLElement;
const press = async (u: User, scope: HTMLElement, key: Key): Promise<void> => u.click(within(scope).getByRole("button", { name: new RegExp(`^${copy("en", key)}`) }));
const askLink = (): Promise<HTMLElement> => screen.findByRole("dialog", { name: copy("en", "team.link_title") });
const askReset = (): Promise<HTMLElement> => screen.findByRole("alertdialog", { name: copy("en", "team.reset_title") });
const ready = (): Promise<HTMLElement> => screen.findByRole("dialog", { name: copy("en", "team.issued_title") });
const passwordIn = (dialog: HTMLElement): HTMLElement => within(dialog).getByLabelText(/^Your password/);
const listQuery = (calls: { path: string }[]): Record<string, string> =>
  Object.fromEntries(new URLSearchParams(calls.filter((c) => c.path.startsWith("/api/members/?")).at(-1)?.path.split("?")[1]));

describe("who sees it", () => {
  test("an administrator reaches it from the Administration group", async () => {
    api();
    const u = await open("/items");
    expect(await screen.findByRole("heading", { level: 2, name: copy("en", "nav.group_admin") })).toBeInTheDocument();
    await u.click(screen.getByRole("link", { name: new RegExp(copy("en", "nav.team")) }));
    expect(await screen.findByRole("heading", { level: 1, name: copy("en", "team.title") })).toBeInTheDocument();
  });

  test.each<Role>(["buyer", "approver", "viewer"])("%s gets no link to it, and forbidden by URL without a request", async (role) => {
    const { calls } = api({}, role);
    await open();
    expect(await screen.findByText(copy("en", "state.forbidden_title"))).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "nav.group_admin"))).not.toBeInTheDocument();
    expect(calls.some((c) => c.path.startsWith("/api/members"))).toBe(false);
  });

  test("an administrator who lost the role gets forbidden from the server's answer", async () => {
    api({ [LIST]: () => apiError(403, "permission_denied") });
    await open();
    expect(await screen.findByText(copy("en", "state.forbidden_title"))).toBeInTheDocument();
  });
});

describe("the list", () => {
  test.each<Language>(["en", "es"])("in %s: role, state and the one action each member allows", async (language) => {
    api();
    await open("/team", language);
    const has = async (who: Member, ...keys: Key[]): Promise<HTMLElement> => {
      const tr = await row(who);
      for (const key of keys) {
        expect(tr).toHaveTextContent(copy(language, key));
      }
      return tr;
    };
    const own = await has(MARIA, "role.admin", "security.status_on", "team.own_account");
    expect(within(own).queryByRole("button")).not.toBeInTheDocument();
    const jose = await has(JOSE, "role.approver", "security.status_on");
    expect(within(jose).getByRole("button", { name: `${copy(language, "team.reset")}: ${JOSE.email}` })).toBeInTheDocument();
    for (const [who, state] of [[ANA, "team.required"], [LUIS, "team.required"], [CARLA, "security.status_off"], [PEDRO, "security.status_pending"]] as const) {
      const tr = await has(who, state);
      expect(within(tr).getByRole("button", { name: `${copy(language, "team.create_link")}: ${who.email}` })).toBeInTheDocument();
    }
    expect(within(await row(LUIS)).getByText(/2026/)).toBeInTheDocument();
    expect(within(await row(ANA)).queryByText(/2026/)).not.toBeInTheDocument();
    const rosa = await has(ROSA, "common.inactive");
    expect(within(rosa).queryByRole("button")).not.toBeInTheDocument();
    expect(within(rosa).queryByText(copy(language, "team.required"))).not.toBeInTheDocument();
  });

  test.each([
    ["on", { two_step: "on", is_active: "true" }],
    ["off", { two_step: "off", is_active: "true" }],
    ["pending", { two_step: "pending", is_active: "true" }],
    ["missing", { two_step_missing: "true" }],
    ["nonsense", {}],
  ])("the status filter %s asks the server for it", async (status, expected) => {
    const { calls } = api();
    await open(`/team?q=ana&status=${status}&sort=-two_step&size=10`);
    await row(ANA);
    expect(listQuery(calls)).toEqual({ search: "ana", ordering: "-two_step", page: "1", page_size: "10", ...expected });
  });

  test("choosing a status and clearing the filters", async () => {
    const { calls } = api();
    const u = await open();
    await row(ANA);
    await u.selectOptions(screen.getByRole("combobox", { name: copy("en", "team.col_status") }), "missing");
    await waitFor(() => {
      expect(listQuery(calls)).toHaveProperty("two_step_missing", "true");
    });
    await u.click(screen.getByRole("button", { name: copy("en", "common.clear_filters") }));
    await waitFor(() => {
      expect(listQuery(calls)).not.toHaveProperty("two_step_missing");
    });
  });

  test("a failed load says so with its code, and never looks empty", async () => {
    api({ [LIST]: () => apiError(500, "server_error") });
    await open();
    expect(await screen.findByText(/server_error/)).toBeInTheDocument();
    expect(screen.queryByText(copy("en", "common.no_results"))).not.toBeInTheDocument();
  });
});

describe("one-time link", () => {
  test("step-up, password, then the link shown once and gone after Done", async () => {
    const { calls, count } = api({ [STATUS]: proof(false), [LINK_ANA]: issued });
    const u = await open();
    await press(u, await row(ANA), "team.create_link");
    const stepUp = await screen.findByRole("alertdialog", { name: copy("en", "stepup.title") });
    expect(count(LINK_ANA)).toBe(0);
    await u.type(within(stepUp).getByLabelText(/^Code/), "123456");
    await press(u, stepUp, "stepup.submit");

    const ask = await askLink();
    expect(within(ask).getByText(new RegExp(ANA.email))).toBeInTheDocument();
    expect(passwordIn(ask)).toHaveFocus();
    await press(u, ask, "team.link_submit");
    expect(within(ask).getByText(copy("en", "val.required"))).toBeInTheDocument();
    expect(count(LINK_ANA)).toBe(0);
    await u.type(passwordIn(ask), "my-password{Enter}");

    const done = await ready();
    expect(calls.find((c) => c.path === "/api/members/3/mfa/enrolment-link/")?.body).toEqual({ password: "my-password" });
    expect(within(done).getByLabelText(copy("en", "team.issued_label"))).toHaveValue(URL);
    expect(within(done).getByText(new RegExp(`${ANA.email}.*2026`))).toBeInTheDocument();
    expect(within(done).queryByText(copy("en", "team.reset_done"))).not.toBeInTheDocument();
    await waitFor(() => {
      expect(calls.filter((c) => c.path.startsWith("/api/members/?"))).toHaveLength(2); // the list shows the new link
    });
    await press(u, done, "team.issued_done");
    expect(document.body.innerHTML).not.toContain("secret-token");
    expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toMatch(/secret-token|my-password/);
    expect(window.location.href).not.toMatch(/secret-token|my-password/);
    expect(calls.every((c) => !/secret-token|my-password/.test(c.path))).toBe(true);
  });

  test("a recent proof skips the step-up", async () => {
    api();
    const u = await open();
    await press(u, await row(ANA), "team.create_link");
    await askLink();
    expect(screen.queryByText(copy("en", "stepup.title"))).not.toBeInTheDocument();
  });

  test("a proof that ran out meanwhile asks again, then for the password again", async () => {
    const { count } = api({ [LINK_ANA]: [() => apiError(403, "step_up_required", "x", { max_age_minutes: 5 }), issued] });
    const u = await open();
    await press(u, await row(ANA), "team.create_link");
    await u.type(passwordIn(await askLink()), "my-password{Enter}");
    const stepUp = await screen.findByRole("alertdialog", { name: copy("en", "stepup.title") });
    await u.type(within(stepUp).getByLabelText(/^Code/), "123456{Enter}");
    const again = await askLink();
    expect(passwordIn(again)).toHaveValue("");
    await u.type(passwordIn(again), "my-password{Enter}");
    await ready();
    expect(count(LINK_ANA)).toBe(2);
  });

  test("copying says so only when it worked", async () => {
    api({ [LINK_ANA]: issued });
    const u = await open();
    const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("refused"));
    await press(u, await row(ANA), "team.create_link");
    await u.type(passwordIn(await askLink()), "my-password{Enter}");
    const done = await ready();
    const input = within(done).getByLabelText<HTMLInputElement>(copy("en", "team.issued_label"));
    await press(u, done, "team.issued_copy");
    await waitFor(() => {
      expect(input.selectionEnd).toBe(URL.length);
    });
    expect(input).toHaveFocus();
    expect(within(done).getByText(copy("en", "team.issued_copy_failed"))).toBeInTheDocument();
    expect(within(done).queryByText(copy("en", "mfa.copied"))).not.toBeInTheDocument();
    write.mockResolvedValueOnce(undefined);
    await press(u, done, "team.issued_copy");
    expect(await within(done).findByText(copy("en", "mfa.copied"))).toBeInTheDocument();
    expect(write).toHaveBeenLastCalledWith(URL);
  });
});

/** An answer that arrives when the test says so. */
function later(): { handler: Handler; answer: (response: Response) => Promise<void> } {
  let resolve: (response: Response) => void = () => undefined;
  const waiting = new Promise<Response>((done) => {
    resolve = done;
  });
  return {
    handler: () => waiting,
    answer: async (response) => {
      await act(async () => {
        resolve(response);
        await new Promise((done) => setTimeout(done, 20));
      });
    },
  };
}

describe("late answers (review F1)", () => {
  test("a cancelled step-up for one member never touches the dialog of the next", async () => {
    const slow = later();
    const { count } = api({ [STATUS]: [proof(false), proof(false), proof(true)], [STEP_UP]: slow.handler });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const stepUp = await screen.findByRole("alertdialog", { name: copy("en", "stepup.title") });
    await waitFor(() => {
      expect(count(STATUS)).toBe(2); // the dialog reads how long a proof lasts
    });
    await u.type(within(stepUp).getByLabelText(/^Code/), "123456{Enter}");
    await press(u, stepUp, "common.cancel");
    await press(u, await row(ANA), "team.create_link");
    const ask = await askLink();
    await u.type(passwordIn(ask), "typed-for-ana");
    await slow.answer(json(200, { status: "verified", max_age_minutes: 5 }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(within(await askLink()).getByText(new RegExp(ANA.email))).toBeInTheDocument();
    expect(passwordIn(await askLink())).toHaveValue("typed-for-ana");
  });

  test("a cancelled step-up opens nothing", async () => {
    const slow = later();
    api({ [STATUS]: proof(false), [STEP_UP]: slow.handler });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const stepUp = await screen.findByRole("alertdialog", { name: copy("en", "stepup.title") });
    await u.type(within(stepUp).getByLabelText(/^Code/), "123456{Enter}");
    await press(u, stepUp, "common.cancel");
    await slow.answer(json(200, { status: "verified", max_age_minutes: 5 }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  test("once sent, the password dialog stays until the answer: no Cancel, no Esc, no second send", async () => {
    const slow = later();
    const { count } = api({ [RESET_JOSE]: slow.handler });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const ask = await askReset();
    await u.type(passwordIn(ask), "my-password{Enter}");
    const cancel = within(ask).getByRole("button", { name: copy("en", "common.cancel") });
    expect(cancel).toHaveAttribute("aria-disabled", "true");
    await u.click(cancel);
    fireEvent(ask, new Event("cancel", { cancelable: true }));
    await u.type(passwordIn(ask), "{Enter}");
    expect(await askReset()).toBeInTheDocument();
    expect(count(RESET_JOSE)).toBe(1);
    await slow.answer(issued());
    expect(within(await ready()).getByLabelText(copy("en", "team.issued_label"))).toHaveValue(URL);
  });
});

describe("an answer that does not say what happened (review F2)", () => {
  test.each<[string, Handler, RegExp]>([
    ["no answer", () => Promise.reject(new TypeError("Failed to fetch")), /network_error/],
    ["an empty body", () => new Response("", { status: 200 }), /unexpected_response/],
    ["a bad date", () => json(200, { status: "issued", enrolment_url: URL, expires_at: "soon" }), /unexpected_response/],
  ])("%s: says so and loads the list again", async (_name, handler, code) => {
    const { calls } = api({ [RESET_JOSE]: handler });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const ask = await askReset();
    await u.type(passwordIn(ask), "my-password{Enter}");
    expect(await within(ask).findByText(copy("en", "team.outcome_unknown"))).toBeInTheDocument();
    expect(within(ask).getByText(code)).toBeInTheDocument();
    await waitFor(() => {
      expect(calls.filter((c) => c.path.startsWith("/api/members/?"))).toHaveLength(2);
    });
  });
});

describe("the link and the session (review F3)", () => {
  const showLink = async (): Promise<User> => {
    const u = await open();
    await press(u, await row(ANA), "team.create_link");
    await u.type(passwordIn(await askLink()), "my-password{Enter}");
    await ready();
    return u;
  };

  test("a session that expires hides the link; the same person signs in and has it again", async () => {
    const me = userWithRole("admin");
    api({
      [LINK_ANA]: issued,
      "POST /api/auth/token/refresh/": [() => json(200, tokenBody("t1", me)), () => apiError(401, "token_expired")],
      "POST /api/auth/login/": () => json(200, tokenBody("t2", me)),
    });
    const u = await showLink();
    await act(async () => {
      await refreshAccessToken("t1").catch(() => undefined);
    });
    const expired = await screen.findByRole("alertdialog", { name: copy("en", "state.session_expired_title") });
    expect(document.body.innerHTML).not.toContain("secret-token");
    await u.type(within(expired).getByLabelText(/^Password/), "my-password");
    await u.click(within(expired).getByRole("button", { name: copy("en", "state.session_expired_cta") }));
    expect(within(await ready()).getByLabelText(copy("en", "team.issued_label"))).toHaveValue(URL);
  });

  test("a logout in another tab removes the link", async () => {
    api({
      [LINK_ANA]: issued,
      "POST /api/auth/token/refresh/": [() => json(200, tokenBody("t1", userWithRole("admin"))), () => apiError(401, "refresh_token_missing")],
    });
    await showLink();
    const other = new BroadcastChannel("inventory-auth");
    other.postMessage({ kind: "session_ended", reason: "logout" });
    expect(await screen.findByText(copy("en", "auth.logged_out_notice"), {}, { timeout: 3000 })).toBeInTheDocument();
    other.close();
    expect(document.body.innerHTML).not.toContain("secret-token");
  });

  test("Esc closes the link dialog and forgets the link", async () => {
    api({ [LINK_ANA]: issued });
    await showLink();
    fireEvent(await ready(), new Event("cancel", { cancelable: true }));
    await waitFor(() => {
      expect(document.body.innerHTML).not.toContain("secret-token");
    });
  });
});

test("creating a link for someone who set it up meanwhile says so and reloads the list", async () => {
  const { calls } = api({ [LINK_ANA]: () => apiError(409, "mfa_already_enabled") });
  const u = await open();
  await press(u, await row(ANA), "team.create_link");
  const ask = await askLink();
  await u.type(passwordIn(ask), "my-password{Enter}");
  expect(await within(ask).findByText(copy("en", "err.mfa_already_enabled"))).toBeInTheDocument();
  await waitFor(() => {
    expect(calls.filter((c) => c.path.startsWith("/api/members/?"))).toHaveLength(2);
  });
});

describe("reset", () => {
  test("warns first with the focus on Cancel, then resets and shows the new link", async () => {
    const { count } = api({ [RESET_JOSE]: issued });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const ask = await askReset();
    expect(within(ask).getByRole("button", { name: copy("en", "common.cancel") })).toHaveFocus();
    for (const key of ["team.reset_effect_sessions", "team.reset_effect_app", "team.reset_effect_link", "team.reset_audit"] as const) {
      expect(within(ask).getByText(copy("en", key))).toBeInTheDocument();
    }
    await u.click(within(ask).getByRole("button", { name: copy("en", "common.cancel") }));
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(count(RESET_JOSE)).toBe(0);

    await press(u, await row(JOSE), "team.reset");
    await u.type(passwordIn(await askReset()), "my-password{Enter}");
    const done = await ready();
    expect(within(done).getByText(copy("en", "team.reset_done"))).toBeInTheDocument();
    expect(within(done).getByLabelText(copy("en", "team.issued_label"))).toHaveValue(URL);
    expect(count(RESET_JOSE)).toBe(1);
  });

  test.each<[number, string, Key, boolean]>([
    [400, "current_password_incorrect", "err.password_incorrect", false],
    [403, "self_change_refused", "err.self_change_refused", false],
    [403, "permission_denied", "err.forbidden", false],
    [404, "member_not_found", "err.member_not_found", true],
    [409, "member_inactive", "err.member_inactive", true],
    [409, "mfa_not_enabled", "err.mfa_not_enabled", true],
    [409, "conflict", "err.conflict", true],
    [500, "server_error", "team.outcome_unknown", true],
    [502, "server_error", "team.outcome_unknown", true],
  ])("%i %s stays in the dialog with its text and code", async (status, code, key, stale) => {
    const { calls } = api({ [RESET_JOSE]: () => apiError(status, code) });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const ask = await askReset();
    await u.type(passwordIn(ask), "my-password{Enter}");
    expect(await within(ask).findByText(copy("en", key))).toBeInTheDocument();
    expect(within(ask).getByText(new RegExp(code))).toBeInTheDocument();
    expect(passwordIn(ask)).toHaveValue("");
    await waitFor(() => {
      expect(calls.filter((c) => c.path.startsWith("/api/members/?"))).toHaveLength(stale ? 2 : 1);
    });
  });

  test("a locked account blocks another try", async () => {
    const { count } = api({ [RESET_JOSE]: () => apiError(429, "account_locked", "x", { retry_after: 900 }) });
    const u = await open();
    await press(u, await row(JOSE), "team.reset");
    const ask = await askReset();
    await u.type(passwordIn(ask), "my-password{Enter}");
    expect(await within(ask).findByText(/15 minutes/)).toBeInTheDocument();
    await u.type(passwordIn(ask), "my-password{Enter}");
    expect(count(RESET_JOSE)).toBe(1);
  });
});

test("offline: the actions are off", async () => {
  const { count } = api();
  const u = await open();
  const jose = await row(JOSE);
  setOnline(false);
  await waitFor(() => {
    expect(within(jose).getByRole("button")).toHaveAttribute("aria-disabled", "true");
  });
  await press(u, jose, "team.reset");
  expect(count(STATUS)).toBe(0);
});
