import type React from "react";
import { createContext, useCallback, useContext, useEffect, useMemo, useReducer, useRef } from "react";
import { useTranslation } from "react-i18next";

import * as authApi from "../api/auth";
import { configureClient, refreshAccessToken } from "../api/client";
import { setOnline } from "../api/connectivity";
import { isApiError } from "../api/errors";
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
      return { ...state, status: statusFor(action.user), user: action.user };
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
  const { i18n } = useTranslation();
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
    try {
      await refreshAccessToken(null);
      const user = await authApi.fetchMe();
      dispatch({ type: "signed_in", user });
    } catch (error) {
      if (isApiError(error) && error.status === 401) {
        dispatch({ type: "anonymous", notice: null }); // no session to restore: sign in
      } else {
        dispatch({ type: "boot_failed", error });
      }
    }
  }, []);

  useEffect(() => {
    return configureClient({
      getLanguage: () => i18n.language,
      onSessionLost: (code) => {
        dispatch({ type: "session_lost", code });
      },
      onRemoteSessionEnded: (reason, code) => {
        if (reason === "logout") {
          dispatch({ type: "anonymous", notice: { kind: "logged_out" } });
        } else {
          dispatch({ type: "session_lost", code: code ?? "token_expired" });
        }
      },
      onNoActiveTenant: () => {
        void reloadUser().catch(() => undefined);
      },
      onConnectivity: setOnline,
    });
  }, [i18n, reloadUser]);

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
