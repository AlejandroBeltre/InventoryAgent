import type { CurrencyCode } from "../api/types";
import { useAuth } from "../auth/AuthContext";

/** The currency of the organisation's amounts; null until it has chosen one (S2-34). */
export function useCurrency(): CurrencyCode | null {
  return useAuth().state.user?.tenant?.currency_code ?? null;
}
