import { afterEach, describe, expect, test, vi } from "vitest";

import { configureClient, type ClientHooks } from "./client";
import { announce, type CrossTabSignal } from "./crossTab";
import { getAccessToken, setAccessToken } from "./tokenStore";

const available = typeof BroadcastChannel !== "undefined";

describe.skipIf(!available)("cross-tab channel carries signals only (review F1)", () => {
  let stop: () => void = () => undefined;
  afterEach(() => {
    stop();
  });

  const wire = (): { signals: CrossTabSignal[] } => {
    const signals: CrossTabSignal[] = [];
    const hooks: ClientHooks = {
      getLanguage: () => "en",
      onSessionLost: () => undefined,
      onRemoteSignal: (signal) => signals.push(signal),
      onRefreshed: () => undefined,
      shownUserId: () => null,
      onIdentityChanged: () => undefined,
      onNoActiveTenant: () => undefined,
      onConnectivity: () => undefined,
    };
    stop = configureClient(hooks);
    return { signals };
  };
  const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 30));

  test("a forged token message cannot set or replace a token", async () => {
    const { signals } = wire();
    setAccessToken("mine", 600);
    const forger = new BroadcastChannel("inventory-auth");
    forger.postMessage({ type: "token", token: "attacker-token", expiresAt: Date.now() + 10 ** 9 });
    forger.postMessage({ kind: "refreshed", token: "attacker-token" });
    forger.postMessage({ kind: "signed_in", user: { id: 2 } });
    await settle();
    expect(getAccessToken()).toBe("mine");
    expect(signals).toEqual([]);
    forger.close();
  });

  test("malformed and unknown messages are ignored", async () => {
    const { signals } = wire();
    const forger = new BroadcastChannel("inventory-auth");
    for (const junk of ["hello", 42, null, { kind: "session_ended" }, { kind: "session_ended", reason: "nonsense" }, { kind: "boom" }, [], { kind: "session_ended", reason: "lost", code: "x" }]) {
      forger.postMessage(junk);
    }
    await settle();
    expect(signals).toEqual([]);
    forger.close();
  });

  test("well-formed signals reach the app, and a forged session_ended does not touch the token", async () => {
    const { signals } = wire();
    setAccessToken("mine", 600);
    const other = new BroadcastChannel("inventory-auth");
    other.postMessage({ kind: "session_ended", reason: "logout" });
    other.postMessage({ kind: "signed_in" });
    other.postMessage({ kind: "refreshed" });
    await vi.waitFor(() => {
      expect(signals).toHaveLength(3);
    });
    expect(getAccessToken()).toBe("mine");
    other.close();
  });

  test("announce sends exactly the signal: no token, no user, no code", async () => {
    wire();
    const other = new BroadcastChannel("inventory-auth");
    const heard: unknown[] = [];
    other.onmessage = (event: MessageEvent<unknown>) => heard.push(event.data);
    announce({ kind: "refreshed" });
    announce({ kind: "signed_in" });
    announce({ kind: "session_ended", reason: "logout" });
    await vi.waitFor(() => {
      expect(heard).toHaveLength(3);
    });
    expect(heard).toEqual([{ kind: "refreshed" }, { kind: "signed_in" }, { kind: "session_ended", reason: "logout" }]);
    other.close();
  });
});
