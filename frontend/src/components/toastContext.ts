import type { ParseKeys } from "i18next";
import { createContext, useContext } from "react";

export type ShowToast = (key: ParseKeys) => void;

export const ToastContext = createContext<ShowToast | null>(null);

/** Short confirmation at the bottom of the screen. Never for failures: those are banners. */
export function useToast(): ShowToast {
  const show = useContext(ToastContext);
  if (show === null) {
    throw new Error("useToast must be used inside <ToastProvider>");
  }
  return show;
}
