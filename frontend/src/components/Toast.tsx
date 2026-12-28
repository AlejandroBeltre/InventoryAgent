import type { ParseKeys } from "i18next";
import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ToastContext } from "./toastContext";

export const TOAST_MS = 4000;

/** Holds the toasts above the routed page, so a toast survives the navigation after a save. */
export function ToastProvider({ children }: { children: React.ReactNode }): React.JSX.Element {
  const { t } = useTranslation();
  const [toasts, setToasts] = useState<{ id: number; key: ParseKeys; values?: Readonly<Record<string, number>> }[]>([]);
  const nextId = useRef(0);
  const timers = useRef(new Set<ReturnType<typeof setTimeout>>());

  const show = useCallback((key: ParseKeys, values?: Readonly<Record<string, number>>): void => {
    nextId.current += 1;
    const id = nextId.current;
    setToasts((current) => [...current, { id, key, values }]);
    const timer = setTimeout(() => {
      timers.current.delete(timer);
      setToasts((current) => current.filter((toast) => toast.id !== id));
    }, TOAST_MS);
    timers.current.add(timer);
  }, []);

  useEffect(() => {
    const pending = timers.current;
    return () => {
      pending.forEach(clearTimeout);
      pending.clear();
    };
  }, []);

  return (
    <ToastContext value={show}>
      {children}
      <div id="toasts" role="status">
        {toasts.map((toast) => (
          <div className="toast" key={toast.id}>
            {t(toast.key, { ...toast.values })}
          </div>
        ))}
      </div>
    </ToastContext>
  );
}
