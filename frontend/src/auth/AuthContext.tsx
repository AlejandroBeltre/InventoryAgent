import type React from "react";
import { createContext, useCallback, useContext, useEffect, useMemo, useReducer, useRef } from "react";

/** Signals from other tabs are coalesced for this long, so a burst causes at most one check. */
export const SIGNAL_DEBOUNCE_MS = 300;
import { I18nContext } from "react-i18next";

import * as authApi from "../api/auth";
import { confirmEnrolment, type EnrolmentAuth } from "../api/mfa";
import { configureClient, endsSession, forgetSession, refreshAccessToken, signInCount } from "../api/client";
import type { CrossTabSignal } from "../api/crossTab";
import { clearAccessSession, getAccessToken } from "../api/tokenStore";
import { appReload } from "./appReload";
import { setOnline } from "../api/connectivity";
import { IDENTITY_CHANGED, isApiError } from "../api/errors";
import type { CurrentUser, PasswordChangeRequest } from "../api/types";

// The auth store: who is signed in (from GET /api/auth/me/, never from a token), whether the
// session ended under the user's hands, and the one-shot notice for the login page.
// The access token itself lives in api/tokenStore (memory only).

export type AuthStatus = "booting" | "boot_failed" | "anonymous" | "active" | "no_tenant";

export type Notice =
  | { kind: "logged_out" }
  | { kind: "session_expired" }
  | { kind: "password_reset_done" }
  | { kind: "logout_failed"; error: unknown };

export interface AuthState {
  status: AuthStatus;
  user: CurrentUser | null;
  /** The session ended while the user is working: the dialog shows, the page and its forms stay. */
  sessionExpired: boolean;
  notice: Notice | null;
  bootError: unknown;
  /** Machine code that ended the session (shown in the dialog). */
  sessionCode: string | null;
}

type Action =
  | { type: "boot_failed"; error: unknown }
  | { type: "booting" }
  | { type: "signed_in"; user: CurrentUser }
  | { type: "anonymous"; notice: Notice | null }
  | { type: "session_lost"; code: string }
  | { type: "notice"; notice: Notice }
  | { type: "user_reloaded"; user: CurrentUser }
  | { type: "clear_notice" };

function statusFor(user: CurrentUser): AuthStatus {
  return user.state === "active" ? "active" : "no_tenant";
}

const initialState: AuthState = { status: "booting", user: null, sessionExpired: false, notice: null, bootError: null, sessionCode: null };

export function authReducer(state: AuthState, action: Action): AuthState {
  switch (action.type) {
    case "booting":
      return { ...initialState };
    case "boot_failed":
      return { ...state, status: "boot_failed", bootError: action.error };
    case "signed_in":
      return { status: statusFor(action.user), user: action.user, sessionExpired: false, notice: null, bootError: null, sessionCode: null };
    case "user_reloaded":
      // Only news about the user on screen. Anyone else's answer came too late (S2-08 review F2).
      return state.user?.id === action.user.id ? { ...state, status: statusFor(action.user), user: action.user } : state;
    case "anonymous":
      return { status: "anonymous", user: null, sessionExpired: false, notice: action.notice, bootError: null, sessionCode: null };
    case "session_lost":
      if (state.status !== "active" && state.status !== "no_tenant") {
        return state; // never signed in on this page: the login screen is the answer
      }
      return { ...state, sessionExpired: true, sessionCode: action.code };
    case "notice":
      return { ...state, notice: action.notice };
    case "clear_notice":
      return { ...state, notice: null };
  }
}

export interface AuthContextValue {
  state: AuthState;
  login: (email: string, password: string) => Promise<authApi.LoginOutcome>;
  completeMfa: (challenge: string, code: string) => Promise<authApi.LoginOutcome>;
  /** Confirm an MFA setup and answer with the recovery codes. Completes a stopped login. */
  completeEnrolment: (auth: EnrolmentAuth, code: string) => Promise<string[]>;
  logout: () => Promise<void>;
  changePassword: (request: PasswordChangeRequest) => Promise<void>;
  reloadUser: () => Promise<void>;
  retryBoot: () => void;
  clearNotice: () => void;
  /** After a completed reset: the login page shows auth.reset_done. */
  announcePasswordReset: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (value === null) {
    throw new Error("useAuth must be used inside <AuthProvider>");
  }
  return value;
}

export function AuthProvider({ children }: { children: React.ReactNode }): React.JSX.Element {
  // The instance itself. useTranslation wraps it anew on every language change, which would run the
  // client effect below again: its cleanup resets the client to Spanish just as the screens ask the
  // server for their texts in the new language (S2-40).
  const i18n = useContext(I18nContext)?.i18n;
  if (i18n === undefined) {
    throw new Error("AuthProvider must be used inside <I18nextProvider>");
  }
  const [state, dispatch] = useReducer(authReducer, initialState);
  const bootStarted = useRef(false);

  const applyOutcome = useCallback((outcome: authApi.LoginOutcome): authApi.LoginOutcome => {
    if (outcome.kind === "signed_in") {
      dispatch({ type: "signed_in", user: outcome.user });
    }
    return outcome;
  }, []);

  const reloadUser = useCallback(async (): Promise<void> => {
    const user = await authApi.fetchMe();
    dispatch({ type: "user_reloaded", user });
  }, []);

  const boot = useCallback(async (): Promise<void> => {
    dispatch({ type: "booting" });
    const signIns = signInCount();
    try {
      // Quiet: a visitor with no session is not "session lost" and must not tell other tabs so (F4).
      await refreshAccessToken(null, { quiet: true });
      const user = await authApi.fetchMe();
      dispatch({ type: "signed_in", user });
    } catch (error) {
      if (signInCount() !== signIns) {
        return; // the user signed in here while this ran: that sign-in decides what is shown
      }
      if (isApiError(error) && error.status === 401) {
        dispatch({ type: "anonymous", notice: null }); // no session to restore: sign in
      } else {
        dispatch({ type: "boot_failed", error });
      }
    }
  }, []);

  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);
  const verifying = useRef(false);

  /**
   * Ask the server who the cookie belongs to now. If it is not the user this tab shows, drop the
   * tab's state and reload into the new identity; never keep acting as someone else (F1).
   */
  const verifyIdentity = useCallback(async (quiet: boolean): Promise<void> => {
    const shown = stateRef.current.user;
    if (shown === null || verifying.current) {
      return;
    }
    verifying.current = true;
    try {
      const me = await authApi.fetchMe({ quiet });
      if (me.id !== shown.id) {
        clearAccessSession();
        appReload.run();
        return;
      }
      dispatch({ type: "user_reloaded", user: me });
    } catch (error) {
      // Loud checks: the client already reported a dead session. Quiet checks: say it here, so the
      // tab does not keep showing a user whose session is over (F7). A network failure keeps the page.
      if (quiet && isApiError(error) && error.code !== IDENTITY_CHANGED && endsSession(error)) {
        dispatch({ type: "session_lost", code: error.code });
      }
    } finally {
      verifying.current = false;
    }
  }, []);

  const handleSignals = useCallback(
    async (signals: ReadonlySet<CrossTabSignal["kind"]>, reason: "logout" | "lost" | null): Promise<void> => {
      const current = stateRef.current;
      const signedIn = current.status === "active" || current.status === "no_tenant";
      const ended = signals.has("session_ended");
      if (!signedIn) {
        if (signals.has("signed_in") && current.status !== "booting") {
          void boot(); // another tab signed in: pick up that session
        }
        return;
      }
      if (ended || signals.has("signed_in")) {
        try {
          // Hint only: check through the cookie, quietly, under the Web Lock.
          await refreshAccessToken(getAccessToken(), { quiet: true });
        } catch (error) {
          if (isApiError(error) && error.status === 401 && error.code !== IDENTITY_CHANGED) {
            if (reason === "logout") {
              forgetSession();
            }
            dispatch(
              reason === "logout"
                ? { type: "anonymous", notice: { kind: "logged_out" } }
                : { type: "session_lost", code: error.code },
            );
          }
          return;
        }
      }
      await verifyIdentity(true);
    },
    [boot, verifyIdentity],
  );
  const pendingReason = useRef<"logout" | "lost" | null>(null);
  const pendingSignals = useRef<Set<CrossTabSignal["kind"]>>(new Set());
  const signalTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const stop = configureClient({
      getLanguage: () => i18n.language,
      onSessionLost: (code) => {
        dispatch({ type: "session_lost", code });
      },
      onRemoteSignal: (signal) => {
        pendingSignals.current.add(signal.kind);
        if (signal.kind === "session_ended") {
          pendingReason.current = signal.reason;
        }
        signalTimer.current ??= setTimeout(() => {
          const batch = new Set(pendingSignals.current);
          pendingSignals.current.clear();
          signalTimer.current = null;
          const reason = pendingReason.current;
          pendingReason.current = null;
          void handleSignals(batch, reason);
        }, SIGNAL_DEBOUNCE_MS);
      },
      onRefreshed: () => {
        void verifyIdentity(false);
      },
      onIdentityChanged: () => {
        appReload.run();
      },
      onNoActiveTenant: () => {
        void reloadUser().catch(() => undefined);
      },
      onConnectivity: setOnline,
    });
    return () => {
      stop();
      if (signalTimer.current !== null) {
        clearTimeout(signalTimer.current);
        signalTimer.current = null;
      }
    };
  }, [i18n, reloadUser, handleSignals, verifyIdentity]);

  useEffect(() => {
    if (!bootStarted.current) {
      bootStarted.current = true;
      void boot();
    }
  }, [boot]);

  const value = useMemo<AuthContextValue>(
    () => ({
      state,
      login: async (email, password) => applyOutcome(await authApi.login(email, password)),
      completeMfa: async (challenge, code) => applyOutcome(await authApi.verifyMfa(challenge, code)),
      completeEnrolment: async (auth, code) => {
        const done = await confirmEnrolment(auth, code);
        if (done.user !== null) {
          dispatch({ type: "signed_in", user: done.user });
        }
        return done.recoveryCodes;
      },
      logout: async () => {
        try {
          await authApi.logoutRequest();
          dispatch({ type: "anonymous", notice: { kind: "logged_out" } });
        } catch (error) {
          // The local session is gone either way; say plainly that the server may not know.
          dispatch({ type: "anonymous", notice: { kind: "logout_failed", error } });
        }
      },
      changePassword: async (request) => {
        await authApi.changePassword(request);
        await reloadUser();
      },
      reloadUser,
      retryBoot: () => {
        void boot();
      },
      clearNotice: () => {
        dispatch({ type: "clear_notice" });
      },
      announcePasswordReset: () => {
        dispatch({ type: "notice", notice: { kind: "password_reset_done" } });
      },
    }),
    [state, applyOutcome, reloadUser, boot],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
