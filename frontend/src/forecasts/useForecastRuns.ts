import { useCallback, useEffect, useRef, useState } from "react";

import { endsSession } from "../api/client";
import { newestRun } from "../api/forecasts";
import type { ForecastRun } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { useLanguage } from "../i18n/useLanguage";

const FAST_MS = 2000;
const SLOW_MS = 10_000;
/** A small catalogue is done within these; a longer run is asked about less often. */
const FAST_POLLS = 15;

export interface Runs {
  /** The newest run, whatever became of it. */
  latest: ForecastRun | null;
  /** The newest run that completed: the one whose forecasts every list shows. */
  completed: ForecastRun | null;
  /** When the API gave this answer (ms since 1970), to tell how old the forecast is. */
  askedAt: number;
}

export interface WatchedRuns {
  runs: Runs | null;
  /** Why the latest question failed. The runs shown are then an old answer. */
  error: unknown;
  /** Ask again now. */
  refresh: () => void;
}

export const isWorking = (run: ForecastRun | null): boolean => run?.status === "queued" || run?.status === "running";
const isCompleted = (run: ForecastRun | null): boolean => run?.status === "succeeded" || run?.status === "partial";

/** The forecast runs that matter now, asked for again and again while a worker is on one. */
export function useForecastRuns(): WatchedRuns {
  const { state } = useAuth();
  const { language } = useLanguage(); // the reason of a failure comes in the language of the request
  const { sessionExpired } = state;
  const [answer, setAnswer] = useState<{ runs: Runs | null; error: unknown }>({ runs: null, error: null });
  const [version, setVersion] = useState(0);
  const polls = useRef(0);

  useEffect(() => {
    if (sessionExpired) {
      return undefined;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    polls.current = 0;
    const ask = async (): Promise<void> => {
      let next = SLOW_MS;
      try {
        const latest = await newestRun({}, controller.signal);
        const completed = isCompleted(latest) || latest === null ? latest : await newestRun({ completed: true }, controller.signal);
        if (controller.signal.aborted) {
          return;
        }
        setAnswer({ runs: { latest, completed, askedAt: Date.now() }, error: null });
        if (!isWorking(latest)) {
          return;
        }
        polls.current += 1;
        next = polls.current <= FAST_POLLS ? FAST_MS : SLOW_MS;
      } catch (error) {
        if (controller.signal.aborted || endsSession(error)) {
          return;
        }
        setAnswer((previous) => ({ ...previous, error }));
      }
      timer = setTimeout(() => void ask(), next);
    };
    void ask();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [version, sessionExpired, language]);

  const refresh = useCallback((): void => {
    setVersion((current) => current + 1);
  }, []);
  return { ...answer, refresh };
}
