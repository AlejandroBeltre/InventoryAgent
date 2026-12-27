import type { ParseKeys } from "i18next";
import type React from "react";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import { ErrorBanner } from "../components/Banner";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { Icon } from "../components/Icon";
import { useToast } from "../components/toastContext";
import { useFailure } from "../components/useFailure";
import { serverProblems } from "./recordForm";

export interface ActivationOptions<Row> {
  /** Says which record it is: "Deactivate: Arroz selecto". */
  rowName: (row: Row) => string;
  /** May use {name}. */
  titleKey: ParseKeys;
  bodyKey: ParseKeys;
  setActive: (id: number, active: boolean) => Promise<unknown>;
  onChanged: () => void;
}

export interface Activation<Row> {
  /** The row's icon button: Deactivate asks first, Reactivate does not (flows.md S2-08). */
  button: (row: Row) => React.JSX.Element;
  /** The confirmation while it is open, or the reason the last change failed. */
  feedback: React.JSX.Element | null;
}

/** Deactivate and reactivate records of a table. */
export function useActivation<Row extends { id: number; is_active: boolean }>(options: ActivationOptions<Row>): Activation<Row> {
  const { rowName, titleKey, bodyKey, setActive, onChanged } = options;
  const { t } = useTranslation();
  const online = useOnline();
  const toast = useToast();
  const failure = useFailure();
  const [confirming, setConfirming] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [reasons, setReasons] = useState<string[]>([]);

  const change = async (row: Row): Promise<void> => {
    if (busy || failure.blocked || !online) {
      return;
    }
    failure.clear();
    setBusy(true);
    try {
      await setActive(row.id, !row.is_active);
      setConfirming(null);
      toast(row.is_active ? "toast.deactivated" : "toast.reactivated");
      onChanged();
    } catch (problem) {
      setReasons(serverProblems(problem, [])?.other ?? []);
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };

  const button = (row: Row): React.JSX.Element => {
    const label = t(row.is_active ? "items.deactivate" : "items.reactivate");
    return (
      <button
        type="button"
        className="btn btn-icon btn-quiet"
        aria-label={`${label}: ${rowName(row)}`}
        title={label}
        aria-disabled={online && !busy ? undefined : true}
        onClick={() => {
          if (!online || busy) {
            return;
          }
          failure.clear();
          if (row.is_active) {
            setConfirming(row);
          } else {
            void change(row);
          }
        }}
      >
        <Icon name={row.is_active ? "block" : "check_circle"} />
      </button>
    );
  };

  const problem =
    failure.error === null ? null : (
      <ErrorBanner error={failure.error}>
        {reasons.map((text) => (
          <p key={text}>{text}</p>
        ))}
      </ErrorBanner>
    );
  const feedback =
    confirming === null ? (
      problem
    ) : (
      <ConfirmDialog
        title={t(titleKey, { name: rowName(confirming) })}
        body={t(bodyKey)}
        confirmLabel={t("items.deactivate")}
        busy={busy}
        blocked={failure.blocked || !online}
        problem={problem}
        onConfirm={() => void change(confirming)}
        onCancel={() => {
          failure.clear();
          setConfirming(null);
        }}
      />
    );
  return { button, feedback };
}
