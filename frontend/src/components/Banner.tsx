import type React from "react";
import { forwardRef } from "react";
import { useTranslation } from "react-i18next";

import type { ErrorText } from "../i18n/errorText";
import { Icon, type IconName } from "./Icon";

export type BannerKind = "danger" | "warning" | "success" | "info";

const KIND_ICON: Record<BannerKind, IconName> = {
  danger: "error",
  warning: "warning",
  success: "check_circle",
  info: "info",
};

interface BannerProps {
  kind: BannerKind;
  title?: string;
  /** Overrides the default: danger is an alert, the rest are status. A note is not announced by itself. */
  role?: "alert" | "status" | "note";
  id?: string;
  className?: string;
  /** Updated text that must not be re-announced on every change (countdowns). */
  liveOff?: boolean;
  children?: React.ReactNode;
}

export const Banner = forwardRef<HTMLDivElement, BannerProps>(function Banner(
  { kind, title, role, id, className, liveOff, children },
  ref,
) {
  return (
    <div
      ref={ref}
      id={id}
      tabIndex={id === undefined ? undefined : -1}
      className={`banner banner-${kind}${className === undefined ? "" : ` ${className}`}`}
      role={role ?? (kind === "danger" ? "alert" : "status")}
      aria-live={liveOff === true ? "off" : undefined}
    >
      <Icon name={KIND_ICON[kind]} className="ico" />
      <div>
        {title === undefined ? null : <h3>{title}</h3>}
        {children}
      </div>
    </div>
  );
});

/** "Error code: x" and, for server failures, "Request ID: y". Always shown with an error (loud failure). */
export function ErrorCodeLine({ code, requestId }: { code: string; requestId?: string | null }): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <p className="muted">
      <span className="code">{t("common.error_code", { code })}</span>
      {requestId === undefined || requestId === null ? null : (
        <>
          {" "}
          <span className="code">{t("common.request_id", { id: requestId })}</span>
        </>
      )}
    </p>
  );
}

/** A danger banner for a failed request: design text (or the server message) plus the code. */
export const ErrorBanner = forwardRef<HTMLDivElement, { error: ErrorText; id?: string; children?: React.ReactNode }>(
  function ErrorBanner({ error, id, children }, ref) {
    return (
      <Banner ref={ref} kind="danger" id={id} title={error.text}>
        <ErrorCodeLine code={error.code} requestId={error.requestId} />
        {children}
      </Banner>
    );
  },
);
