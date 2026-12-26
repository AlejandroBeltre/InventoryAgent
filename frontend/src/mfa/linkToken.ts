// The one-time enrolment token of <web app>/mfa-setup#token=... (S2-26, S2-33).
//
// main.tsx imports this module FIRST. Importing it reads the token into memory and removes the
// fragment from the address bar and the history entry, before the router, an error tracker or any
// other script can read the location. The token is never stored, logged or put in a URL again.

export const MFA_SETUP_PATH = "/mfa-setup";

/** A new object for every link opened, so the page starts again even for the same link. */
export interface EnrolmentLink {
  readonly token: string;
}

let current: EnrolmentLink | null = null;
const listeners = new Set<() => void>();

function publish(next: EnrolmentLink | null): void {
  if (current !== next) {
    current = next;
    listeners.forEach((listener) => {
      listener();
    });
  }
}

function captureLinkToken(): void {
  const { pathname, search, hash } = window.location;
  if (pathname.replace(/\/+$/, "") !== MFA_SETUP_PATH || hash === "") {
    return;
  }
  const token = new URLSearchParams(hash.slice(1)).get("token");
  if (token === null) {
    return; // an in-page anchor such as #main
  }
  window.history.replaceState(window.history.state, "", pathname + search);
  publish(token === "" ? null : { token });
}

export function getEnrolmentLink(): EnrolmentLink | null {
  return current;
}

export function clearEnrolmentLink(): void {
  publish(null);
}

export function subscribeToEnrolmentLink(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

captureLinkToken();
// A link pasted into a tab that already shows the page changes only the fragment: no reload.
// `popstate` comes first, and this listener is registered before the router's (S2-33 review F3).
window.addEventListener("popstate", captureLinkToken);
window.addEventListener("hashchange", captureLinkToken);
