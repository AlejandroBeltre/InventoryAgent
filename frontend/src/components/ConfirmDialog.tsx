import type React from "react";
import { useTranslation } from "react-i18next";

import type { ErrorText } from "../i18n/errorText";
import { ErrorBanner } from "./Banner";
import { Dialog } from "./Dialog";

interface ConfirmDialogProps {
  title: string;
  body: string;
  confirmLabel: string;
  /** Defaults to Cancel. */
  cancelLabel?: string;
  busy?: boolean;
  /** Nothing can be confirmed now (offline, or a wait after too many requests). */
  blocked?: boolean;
  error?: ErrorText | null;
  onConfirm: () => void;
  onCancel: () => void;
}

/** Destructive confirmation: focus starts on Cancel, the action is the danger button (components.md). */
export function ConfirmDialog(props: ConfirmDialogProps): React.JSX.Element {
  const { title, body, confirmLabel, cancelLabel, busy, blocked, error, onConfirm, onCancel } = props;
  const { t } = useTranslation();
  const off = busy === true || blocked === true;
  // Not while the request runs: it cannot be called back, so closing would look like a cancel.
  const cancel = (): void => {
    if (busy !== true) {
      onCancel();
    }
  };
  return (
    <Dialog titleId="confirm-title" initialFocusId="confirm-cancel" alert onClose={cancel}>
      <h2 id="confirm-title">{title}</h2>
      <p>{body}</p>
      {error === undefined || error === null ? null : <ErrorBanner error={error} />}
      <div className="actions">
        <button type="button" className="btn" id="confirm-cancel" aria-disabled={busy === true ? true : undefined} onClick={cancel}>
          {cancelLabel ?? t("common.cancel")}
        </button>
        <button
          type="button"
          className="btn btn-danger"
          aria-disabled={off ? true : undefined}
          onClick={() => {
            if (!off) {
              onConfirm();
            }
          }}
        >
          {confirmLabel}
        </button>
      </div>
    </Dialog>
  );
}
