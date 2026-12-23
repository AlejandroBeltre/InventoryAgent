// Tabs of one browser share the HttpOnly refresh cookie, so they share one refresh token chain.
// Refresh rotation means two tabs refreshing with the same cookie at the same moment would trip
// reuse detection (S2-01 review F3). The Web Lock in client.ts serialises refreshes.
//
// This channel carries SIGNALS ONLY. It never carries a token, a user id or any secret
// (S2-07 review F1). A signal is a hint that something changed in the browser's session; the
// receiving tab never adopts anything from it. At most it makes the tab check for itself, through
// the cookie and GET /api/auth/me/, which is rate-limited by the debounce in AuthContext. A forged
// message from the same origin can therefore cause a harmless refresh or identity check, never a
// token change or a mixed identity.

const CHANNEL_NAME = "inventory-auth";

export type SessionEndReason = "logout" | "lost";

/** refreshed: a tab rotated the cookie. signed_in: a tab signed a user in. session_ended: logout or loss. */
export type CrossTabSignal =
  | { kind: "refreshed" }
  | { kind: "signed_in" }
  | { kind: "session_ended"; reason: SessionEndReason };

let channel: BroadcastChannel | null = null;

function isSignal(value: unknown): value is CrossTabSignal {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const v = value as Record<string, unknown>;
  const keys = Object.keys(v);
  if (v["kind"] === "refreshed" || v["kind"] === "signed_in") {
    return keys.length === 1; // nothing else may ride along
  }
  return v["kind"] === "session_ended" && (v["reason"] === "logout" || v["reason"] === "lost") && keys.length === 2;
}

export function startCrossTab(onSignal: (signal: CrossTabSignal) => void): () => void {
  stopCrossTab();
  if (typeof BroadcastChannel === "undefined") {
    return stopCrossTab;
  }
  channel = new BroadcastChannel(CHANNEL_NAME);
  channel.onmessage = (event: MessageEvent<unknown>) => {
    if (isSignal(event.data)) {
      onSignal(event.data);
    }
  };
  return stopCrossTab;
}

export function stopCrossTab(): void {
  channel?.close();
  channel = null;
}

export function announce(signal: CrossTabSignal): void {
  channel?.postMessage(signal);
}
