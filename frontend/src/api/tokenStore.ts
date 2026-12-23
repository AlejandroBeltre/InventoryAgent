// The access token lives in module memory ONLY (S2-01 review). It is never written to
// localStorage, sessionStorage, a cookie, the URL or the console. A page reload loses it on
// purpose; the HttpOnly refresh cookie brings it back through POST /api/auth/token/refresh/.

export interface AccessSession {
  token: string;
  /** Epoch milliseconds after which the server refuses the token. */
  expiresAt: number;
}

/** Refresh this long before the server would refuse the token, so a request does not race it. */
export const EXPIRY_SKEW_MS = 5_000;

let session: AccessSession | null = null;
const listeners = new Set<() => void>();

export function getAccessSession(): AccessSession | null {
  return session;
}

export function getAccessToken(): string | null {
  return session?.token ?? null;
}

export function setAccessSession(next: AccessSession): void {
  session = next;
  notify();
}

export function setAccessToken(token: string, expiresInSeconds: number, now: number = Date.now()): AccessSession {
  const next = { token, expiresAt: now + expiresInSeconds * 1000 };
  setAccessSession(next);
  return next;
}

export function clearAccessSession(): void {
  if (session !== null) {
    session = null;
    notify();
  }
}

export function isAccessExpired(now: number = Date.now()): boolean {
  return session === null || now + EXPIRY_SKEW_MS >= session.expiresAt;
}

export function subscribeAccessSession(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function notify(): void {
  for (const listener of listeners) {
    listener();
  }
}
