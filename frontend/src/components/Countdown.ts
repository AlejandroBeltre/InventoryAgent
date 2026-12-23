import { useSyncExternalStore } from "react";

function subscribeTicking(onTick: () => void): () => void {
  const id = window.setInterval(onTick, 1000);
  return () => {
    window.clearInterval(id);
  };
}

function subscribeIdle(): () => void {
  return () => undefined;
}

/** The current second (rounded up): a snapshot that is stable for one second at a time. */
const nowInSeconds = (): number => Math.ceil(Date.now() / 1000);

/**
 * Seconds left until `until` (epoch ms), ticking once a second; 0 when there is nothing to wait for.
 * Used for Retry-After on lockout and rate limiting.
 */
export function useSecondsLeft(until: number | null): number {
  const now = useSyncExternalStore(until === null ? subscribeIdle : subscribeTicking, nowInSeconds, nowInSeconds);
  return until === null ? 0 : Math.max(0, Math.ceil(until / 1000 - now));
}
