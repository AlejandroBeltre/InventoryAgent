import type { ParseKeys } from "i18next";
import { createContext, useContext } from "react";

export type ShowToast = (key: ParseKeys, values?: Readonly<Record<string, number>>) => void;

export const ToastContext = createContext<ShowToast | null>(null);

/**
 * Short message at the bottom of the screen: a confirmation, or a save that failed after the user
 * left its form. Any other failure is a banner.
 */
export function useToast(): ShowToast {
  const show = useContext(ToastContext);
  if (show === null) {
    throw new Error("useToast must be used inside <ToastProvider>");
  }
  return show;
}
