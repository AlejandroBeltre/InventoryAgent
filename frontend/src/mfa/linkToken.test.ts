import { afterEach, beforeEach, expect, test, vi, type MockInstance } from "vitest";

const TOKEN = "Zm9yLXRlc3RzLW9ubHk_-x";

let listen: MockInstance<typeof window.addEventListener>;

beforeEach(() => {
  vi.resetModules();
  listen = vi.spyOn(window, "addEventListener");
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  // Every test imports a new copy of the module: drop the listener of the previous copy.
  listen.mock.calls.forEach(([type, listener]) => {
    if (type === "hashchange" || type === "popstate") {
      window.removeEventListener(type, listener);
    }
  });
  listen.mockRestore();
});

test("importing the module takes the token and removes it from the address bar and the history entry", async () => {
  window.history.pushState(null, "", `/mfa-setup?a=1#token=${TOKEN}`);
  const entries = window.history.length;
  const link = await import("./linkToken");
  expect(link.getEnrolmentLink()).toEqual({ token: TOKEN });
  expect(window.location.href).toBe(`${window.location.origin}/mfa-setup?a=1`);
  expect(window.history.length).toBe(entries); // replaced, not pushed: Back cannot reach the token
  expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toContain(TOKEN);
});

test("a link pasted into the open page is taken the same way", async () => {
  window.history.replaceState(null, "", "/mfa-setup");
  const link = await import("./linkToken");
  expect(link.getEnrolmentLink()).toBeNull();
  window.history.pushState(null, "", `/mfa-setup#token=${TOKEN}`);
  window.dispatchEvent(new HashChangeEvent("hashchange"));
  expect(link.getEnrolmentLink()).toEqual({ token: TOKEN });
  expect(window.location.hash).toBe("");
  link.clearEnrolmentLink();
  expect(link.getEnrolmentLink()).toBeNull();
});

test("a router listening for popstate never sees the token of a pasted link", async () => {
  window.history.replaceState(null, "", "/mfa-setup");
  await import("./linkToken");
  let seen = "nothing";
  const router = (): void => {
    seen = window.location.href;
  };
  window.addEventListener("popstate", router);
  window.history.pushState(null, "", `/mfa-setup#token=${TOKEN}`);
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.removeEventListener("popstate", router);
  expect(seen).toBe(`${window.location.origin}/mfa-setup`);
});

test("other pages and other fragments are left alone", async () => {
  window.history.replaceState(null, "", `/items#token=${TOKEN}`);
  const link = await import("./linkToken");
  expect(link.getEnrolmentLink()).toBeNull();
  expect(window.location.hash).toBe(`#token=${TOKEN}`);
  window.history.replaceState(null, "", "/mfa-setup#main");
  window.dispatchEvent(new HashChangeEvent("hashchange"));
  expect(link.getEnrolmentLink()).toBeNull();
  expect(window.location.hash).toBe("#main");
});

test("the app's entry imports this module before anything else", async () => {
  const { readFileSync } = await import("node:fs");
  const first = readFileSync("src/main.tsx", "utf8").split("\n").find((line) => line.startsWith("import"));
  expect(first).toContain('"./mfa/linkToken"');
});
