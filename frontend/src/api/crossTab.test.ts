import { afterEach, describe, expect, test, vi } from "vitest";

import { configureClient } from "./client";
import { announceToken } from "./crossTab";
import { getAccessToken, setAccessToken } from "./tokenStore";

const available = typeof BroadcastChannel !== "undefined";

describe.skipIf(!available)("cross-tab sharing (BroadcastChannel)", () => {
  let stop: () => void = () => undefined;
  afterEach(() => {
    stop();
  });

  const wire = (onRemote = vi.fn()): ReturnType<typeof vi.fn> => {
    stop = configureClient({
      getLanguage: () => "en",
      onSessionLost: () => undefined,
      onRemoteSessionEnded: onRemote,
      onNoActiveTenant: () => undefined,
      onConnectivity: () => undefined,
    });
    return onRemote;
  };

  test("a newer token from another tab replaces ours; an older one does not", async () => {
    wire();
    setAccessToken("mine", 600);
    const other = new BroadcastChannel("inventory-auth");
    other.postMessage({ type: "token", token: "theirs", expiresAt: Date.now() + 900_000 });
    await vi.waitFor(() => {
      expect(getAccessToken()).toBe("theirs");
    });
    other.postMessage({ type: "token", token: "stale", expiresAt: Date.now() + 1000 });
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(getAccessToken()).toBe("theirs");
    other.close();
  });

  test("a malformed message is ignored", async () => {
    wire();
    setAccessToken("mine", 600);
    const other = new BroadcastChannel("inventory-auth");
    other.postMessage({ type: "token", token: 42, expiresAt: "soon" });
    other.postMessage({ type: "session_ended", reason: "nonsense", code: 1 });
    other.postMessage("hello");
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(getAccessToken()).toBe("mine");
    other.close();
  });

  test("session_ended from another tab clears memory and tells the app", async () => {
    const onRemote = wire();
    setAccessToken("mine", 600);
    const other = new BroadcastChannel("inventory-auth");
    other.postMessage({ type: "session_ended", reason: "lost", code: "token_reuse_detected" });
    await vi.waitFor(() => {
      expect(onRemote).toHaveBeenCalledWith("lost", "token_reuse_detected");
    });
    expect(getAccessToken()).toBeNull();
    other.close();
  });

  test("announceToken reaches another listener", async () => {
    wire();
    const other = new BroadcastChannel("inventory-auth");
    const received = new Promise<unknown>((resolve) => {
      other.onmessage = (event: MessageEvent<unknown>) => {
        resolve(event.data);
      };
    });
    announceToken("abc", 123);
    await expect(received).resolves.toEqual({ type: "token", token: "abc", expiresAt: 123 });
    other.close();
  });
});
