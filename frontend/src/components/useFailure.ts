import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import { isApiError } from "../api/errors";
import { describeError, type ErrorText } from "../i18n/errorText";
import { useSecondsLeft } from "./Countdown";

export interface FailureState {
  /** The text to show, or null when there is no failure (or its wait is over). */
  error: ErrorText | null;
  /** A 429 told us to wait: the submit button stays aria-disabled until the countdown ends. */
  blocked: boolean;
  /** Increases on every new failure: focus the banner when it changes, not on countdown ticks. */
  version: number;
  set: (failure: unknown) => void;
  clear: () => void;
}

/** The last failed request of a form, with the Retry-After countdown for lockout and rate limits. */
export function useFailure(): FailureState {
  const { t } = useTranslation();
  const [failure, setFailure] = useState<unknown>(null);
  const [until, setUntil] = useState<number | null>(null);
  const [version, setVersion] = useState(0);
  const left = useSecondsLeft(until);

  const set = useCallback((next: unknown): void => {
    setFailure(next);
    setVersion((v) => v + 1);
    setUntil(isApiError(next) && next.status === 429 && next.retryAfter !== null ? Date.now() + next.retryAfter * 1000 : null);
  }, []);
  const clear = useCallback((): void => {
    setFailure(null);
    setUntil(null);
  }, []);

  const waitOver = until !== null && left === 0;
  const error =
    failure === null || waitOver ? null : describeError(t, failure, until === null ? {} : { retryAfterSeconds: left });
  return { error, blocked: until !== null && left > 0, version, set, clear };
}
