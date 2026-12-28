import type React from "react";
import { Component } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorBanner, ErrorCodeLine } from "../components/Banner";
import { usePageTitle } from "../components/usePageTitle";
import { describeError, type ErrorText } from "../i18n/errorText";
import { isApiError } from "../api/errors";

/** Loading: aria-busy region with a visually hidden status and aria-hidden skeleton shapes. */
export function LoadingState(): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <div aria-busy="true">
      <p className="sr-only" role="status">
        {t("state.loading")}
      </p>
      <div aria-hidden="true">
        <div className="skel" style={{ width: "30%" }} />
        <div className="skel" />
        <div className="skel" />
        <div className="skel" />
        <div className="skel" style={{ width: "70%" }} />
      </div>
    </div>
  );
}

/** 403 on a page: the role does not include it (flows.md "Forbidden"). */
export function ForbiddenState(): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useAuth();
  usePageTitle("state.forbidden_title");
  const role = state.user?.role ?? null;
  return (
    <>
      <h1>{t("state.forbidden_title")}</h1>
      <Banner kind="warning" role="alert">
        <p>{t("state.forbidden_body", { role: role === null ? "" : t(`role.${role}`) })}</p>
        <ErrorCodeLine code="forbidden" />
      </Banner>
    </>
  );
}

export function NotFoundState(): React.JSX.Element {
  const { t } = useTranslation();
  usePageTitle("state.not_found_title");
  return (
    <>
      <h1>{t("state.not_found_title")}</h1>
      <Banner kind="info">
        <p>{t("state.not_found_body")}</p>
        <ErrorCodeLine code="not_found" />
        <p>
          <Link to="/">{t("nav.items")}</Link>
        </p>
      </Banner>
    </>
  );
}

/** A failed request shown as a page: server error with its code, request id and Retry. */
export function ServerErrorState({ error, onRetry }: { error: ErrorText; onRetry?: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  usePageTitle("state.server_error_title");
  return (
    <>
      <h1>{t("state.server_error_title")}</h1>
      <ErrorBanner error={error}>
        <p>{t("state.server_error_body")}</p>
        {onRetry === undefined ? null : (
          <p>
            <button type="button" className="btn" onClick={onRetry}>
              {t("common.retry")}
            </button>
          </p>
        )}
      </ErrorBanner>
    </>
  );
}

/** Too many requests (S2-42): nothing broke, so say what happened and how long to wait. */
function RateLimitedState({ error, onRetry }: { error: ErrorText; onRetry?: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  usePageTitle("state.load_failed_title");
  return (
    <>
      <h1>{t("state.load_failed_title")}</h1>
      <ErrorBanner error={error}>
        {onRetry === undefined ? null : (
          <p>
            <button type="button" className="btn" onClick={onRetry}>
              {t("common.retry")}
            </button>
          </p>
        )}
      </ErrorBanner>
    </>
  );
}

/** Pick the right page for a failed load: 403, 404, 429 or the server error with its code. */
export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  if (isApiError(error) && error.status === 403 && error.code !== "no_active_tenant") {
    return <ForbiddenState />;
  }
  if (isApiError(error) && error.status === 404) {
    return <NotFoundState />;
  }
  if (isApiError(error) && error.code === "rate_limited") {
    return <RateLimitedState error={describeError(t, error)} onRetry={onRetry} />;
  }
  return <ServerErrorState error={describeError(t, error)} onRetry={onRetry} />;
}

/** A list or record that could not be loaded: never shown as an empty list (NFR-1). */
export function LoadFailedBanner({ error, onRetry }: { error: unknown; onRetry: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  const described = describeError(t, error);
  return (
    <Banner kind="danger" title={t("state.load_failed_title")}>
      <p>{t("state.load_failed_body")}</p>
      {described.text === "" ? null : <p>{described.text}</p>}
      <ErrorCodeLine code={described.code} requestId={described.requestId} />
      <p>
        <button type="button" className="btn" onClick={onRetry}>
          {t("common.retry")}
        </button>
      </p>
    </Banner>
  );
}

interface BoundaryProps {
  children: React.ReactNode;
}
interface BoundaryState {
  failed: boolean;
}

/** Last line of defence: a render crash is shown as a server-style error, never a blank page. */
export class AppErrorBoundary extends Component<BoundaryProps, BoundaryState> {
  override state: BoundaryState = { failed: false };

  static getDerivedStateFromError(): BoundaryState {
    return { failed: true };
  }

  override render(): React.ReactNode {
    if (this.state.failed) {
      return <BoundaryFallback />;
    }
    return this.props.children;
  }
}

function BoundaryFallback(): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <main id="main" className="centerpage">
      <ServerErrorState
        error={{ text: t("err.server_error"), code: "client_error", requestId: null, localised: true }}
        onRetry={() => {
          window.location.reload();
        }}
      />
    </main>
  );
}
