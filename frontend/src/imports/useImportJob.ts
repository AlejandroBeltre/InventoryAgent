import { useCallback, useEffect, useState } from "react";

import { endsSession } from "../api/client";
import { isApiError } from "../api/errors";
import { getImport } from "../api/imports";
import type { ImportJobDetail } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { useLanguage } from "../i18n/useLanguage";
import { isWorking } from "./jobState";

const FAST_MS = 1000;
const SLOW_MS = 5000;
/** A stalled job either recovers or is marked as failed by the server, minutes later: keep asking, but gently. */
export const STALLED_MS = 15_000;
/** Most files are done within these; a longer job is asked about less often. */
const FAST_POLLS = 15;

interface Answer {
  id: number;
  job: ImportJobDetail | null;
  /** Why the latest question failed. The job shown is then an old answer. */
  error: unknown;
}

export interface WatchedJob {
  job: ImportJobDetail | null;
  error: unknown;
  /** Ask again now. */
  refresh: () => void;
  /** Show a job that the API just returned, and watch it from there. */
  adopt: (job: ImportJobDetail) => void;
}

const isFinal = (error: unknown): boolean => isApiError(error) && (error.status === 403 || error.status === 404);

/** One import job, asked for again and again while a worker is on it. */
export function useImportJob(id: number | null): WatchedJob {
  const { state } = useAuth();
  const { language } = useLanguage(); // its messages come in the language of the request
  const { sessionExpired } = state;
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (id === null || sessionExpired) {
      return undefined;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let polls = 0;
    const ask = async (): Promise<void> => {
      try {
        const job = await getImport(id, controller.signal);
        if (controller.signal.aborted) {
          return;
        }
        setAnswer({ id, job, error: null });
        if (isWorking(job)) {
          polls += 1;
          timer = setTimeout(() => void ask(), job.is_stalled ? STALLED_MS : polls <= FAST_POLLS ? FAST_MS : SLOW_MS);
        }
      } catch (error) {
        if (controller.signal.aborted || endsSession(error)) {
          return;
        }
        setAnswer((previous) => ({ id, job: previous?.id === id ? previous.job : null, error }));
        if (!isFinal(error)) {
          timer = setTimeout(() => void ask(), SLOW_MS);
        }
      }
    };
    void ask();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, version, sessionExpired, language]);

  const refresh = useCallback((): void => {
    setVersion((current) => current + 1);
  }, []);
  const adopt = useCallback((job: ImportJobDetail): void => {
    setAnswer({ id: job.id, job, error: null });
    setVersion((current) => current + 1);
  }, []);
  const current = answer?.id === id ? answer : null;
  return { job: current?.job ?? null, error: current?.error ?? null, refresh, adopt };
}
