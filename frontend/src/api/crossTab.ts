// Tabs of one browser share the HttpOnly refresh cookie, so they share one refresh token chain.
// Refresh rotation means two tabs refreshing with the same cookie at the same moment would trip
// reuse detection and end the session (S2-01 review F3). Two defences work together:
//   1. a Web Lock (navigator.locks) serialises refreshes across tabs (see client.ts);
//   2. a BroadcastChannel hands the new access token (and "session ended" news) to the other
//      tabs, so a waiting tab can reuse the token instead of refreshing again.
// BroadcastChannel is same-origin only. Where Web Locks or BroadcastChannel are missing, the
// fallback is single-flight inside one tab only; the README documents that limit.

import { setAccessSession } from "./tokenStore";

const CHANNEL_NAME = "inventory-auth";

export type SessionEndReason = "logout" | "lost";

type Message =
  | { type: "token"; token: string; expiresAt: number }
  | { type: "session_ended"; reason: SessionEndReason; code: string | null };

export interface CrossTabHandlers {
  /** Another tab's session ended (logout or refresh failure). Memory was already cleared by the caller. */
  onSessionEnded: (reason: SessionEndReason, code: string | null) => void;
}

let channel: BroadcastChannel | null = null;
let handlers: CrossTabHandlers | null = null;

function isMessage(value: unknown): value is Message {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const v = value as Record<string, unknown>;
  if (v["type"] === "token") {
    return typeof v["token"] === "string" && v["token"] !== "" && typeof v["expiresAt"] === "number" && Number.isFinite(v["expiresAt"]);
  }
  if (v["type"] === "session_ended") {
    return (v["reason"] === "logout" || v["reason"] === "lost") && (v["code"] === null || typeof v["code"] === "string");
  }
  return false;
}

export function startCrossTab(next: CrossTabHandlers, getCurrentExpiry: () => number | null, onClear: () => void): () => void {
  stopCrossTab();
  handlers = next;
  if (typeof BroadcastChannel === "undefined") {
    return stopCrossTab;
  }
  channel = new BroadcastChannel(CHANNEL_NAME);
  channel.onmessage = (event: MessageEvent<unknown>) => {
    const message = event.data;
    if (!isMessage(message)) {
      return;
    }
    if (message.type === "token") {
      const current = getCurrentExpiry();
      if (current === null || message.expiresAt > current) {
        setAccessSession({ token: message.token, expiresAt: message.expiresAt });
      }
      return;
    }
    onClear();
    handlers?.onSessionEnded(message.reason, message.code);
  };
  return stopCrossTab;
}

export function stopCrossTab(): void {
  channel?.close();
  channel = null;
  handlers = null;
}

function post(message: Message): void {
  channel?.postMessage(message);
}

export function announceToken(token: string, expiresAt: number): void {
  post({ type: "token", token, expiresAt });
}

export function announceSessionEnded(reason: SessionEndReason, code: string | null): void {
  post({ type: "session_ended", reason, code });
}
