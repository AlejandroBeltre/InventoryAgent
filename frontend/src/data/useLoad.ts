import { useCallback, useEffect, useRef, useState } from "react";

import { endsSession } from "../api/client";
import { useAuth } from "../auth/AuthContext";

export interface Loaded<T> {
  /** The last answer. Kept while a newer one loads, so a table does not flicker between pages. */
  data: T | null;
  /** Why the latest load failed. Never hidden behind old data: check it first. */
  error: unknown;
  loading: boolean;
  reload: () => void;
}

interface Settled<T> {
  load: (signal: AbortSignal) => Promise<T>;
  version: number;
  data: T | null;
  error: unknown;
}

/**
 * Run `load` now, when its identity changes (wrap it in useCallback) and on reload().
 * When the session ends the page waits behind the sign-in dialog and loads again afterwards.
 */
export function useLoad<T>(load: (signal: AbortSignal) => Promise<T>): Loaded<T> {
  const { state } = useAuth();
  const { sessionExpired } = state;
  const [version, setVersion] = useState(0);
  const [settled, setSettled] = useState<Settled<T> | null>(null);
  const done = useRef<{ load: unknown; version: number } | null>(null);

  useEffect(() => {
    if (sessionExpired || (done.current?.load === load && done.current.version === version)) {
      return undefined;
    }
    const controller = new AbortController();
    load(controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) {
          done.current = { load, version };
          setSettled({ load, version, data, error: null });
        }
      },
      (error: unknown) => {
        if (!controller.signal.aborted && !endsSession(error)) {
          done.current = { load, version };
          setSettled((previous) => ({ load, version, data: previous?.data ?? null, error }));
        }
      },
    );
    return () => {
      controller.abort();
    };
  }, [load, version, sessionExpired]);

  const reload = useCallback((): void => {
    setVersion((current) => current + 1);
  }, []);
  const loading = settled === null || settled.load !== load || settled.version !== version;
  return { data: settled?.data ?? null, error: loading ? null : settled.error, loading, reload };
}
