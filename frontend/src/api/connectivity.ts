// Online or offline, as far as this app can tell: the browser's own flag plus the outcome of
// the last request. A network failure marks the app offline; any HTTP answer marks it online.

import { useSyncExternalStore } from "react";

let online = typeof navigator === "undefined" ? true : navigator.onLine;
const listeners = new Set<() => void>();

export function setOnline(next: boolean): void {
  if (online !== next) {
    online = next;
    for (const listener of listeners) {
      listener();
    }
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useOnline(): boolean {
  return useSyncExternalStore(subscribe, () => online, () => true);
}

export function watchBrowserConnectivity(): () => void {
  const up = (): void => {
    setOnline(true);
  };
  const down = (): void => {
    setOnline(false);
  };
  window.addEventListener("online", up);
  window.addEventListener("offline", down);
  setOnline(navigator.onLine);
  return () => {
    window.removeEventListener("online", up);
    window.removeEventListener("offline", down);
  };
}
