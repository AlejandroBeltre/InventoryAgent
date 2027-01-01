import type React from "react";
import { useEffect, useRef } from "react";

interface DialogProps {
  titleId: string;
  /** Text to read out with the title, because the focus lands after it. */
  describedById?: string | undefined;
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
export function Dialog({ titleId, describedById, initialFocusId, sticky, alert, onClose, children }: DialogProps): React.JSX.Element {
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

  const requestClose = (): void => {
    if (sticky !== true) {
      onClose?.();
    }
  };

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      aria-describedby={describedById}
      role={sticky === true || alert === true ? "alertdialog" : undefined}
      // Only the owner closes the dialog, by unmounting it, so state and DOM agree. Chromium honours
      // preventDefault on `cancel` once and closes on the next Esc, so the key is handled first.
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          event.preventDefault();
          requestClose();
        }
      }}
      onCancel={(event) => {
        event.preventDefault();
        if (event.target === event.currentTarget) {
          requestClose();
        }
      }}
      onClose={(event) => {
        // Closed by the browser anyway (a back gesture, Esc with the focus outside): show it again and ask.
        const dialog = event.currentTarget;
        if (event.target === dialog && !dialog.open && typeof dialog.showModal === "function") {
          dialog.showModal();
          requestClose();
        }
      }}
    >
      {children}
    </dialog>
  );
}
