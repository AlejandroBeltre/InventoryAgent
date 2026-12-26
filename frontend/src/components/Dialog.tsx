import type React from "react";
import { useEffect, useRef } from "react";

interface DialogProps {
  titleId: string;
  /** Element to focus first (default: the first control). */
  initialFocusId?: string;
  /** Session-expired: not dismissible with Esc, role alertdialog. */
  sticky?: boolean;
  /** A question that needs an answer (confirmations): role alertdialog, still dismissible with Esc. */
  alert?: boolean;
  onClose?: () => void;
  children: React.ReactNode;
}

/** Native modal <dialog>: focus trapped by the browser, focus returns to the opener on close. */
export function Dialog({ titleId, initialFocusId, sticky, alert, onClose, children }: DialogProps): React.JSX.Element {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = ref.current;
    if (dialog === null) {
      return undefined;
    }
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (typeof dialog.showModal === "function") {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else {
      dialog.setAttribute("open", ""); // environments without <dialog> modal support (jsdom)
    }
    const first = (initialFocusId === undefined ? null : dialog.querySelector<HTMLElement>(`#${initialFocusId}`)) ?? dialog.querySelector<HTMLElement>("input,select,textarea,button");
    first?.focus();
    return () => {
      if (typeof dialog.close === "function" && dialog.open) {
        dialog.close();
      }
      if (opener !== null && document.contains(opener)) {
        opener.focus();
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs once on open
  }, []);

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      role={sticky === true || alert === true ? "alertdialog" : undefined}
      onCancel={(event) => {
        if (sticky === true) {
          event.preventDefault();
        } else {
          event.preventDefault(); // the owner closes it by unmounting, so state and DOM agree
          onClose?.();
        }
      }}
    >
      {children}
    </dialog>
  );
}
