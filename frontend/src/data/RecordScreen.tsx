import type { ParseKeys } from "i18next";
import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router";

import { useOnline } from "../api/connectivity";
import { isApiError } from "../api/errors";
import { useAuth } from "../auth/AuthContext";
import { canEditData } from "../auth/roles";
import { ErrorBanner } from "../components/Banner";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { FormSummary } from "../components/Field";
import { Icon } from "../components/Icon";
import { useToast } from "../components/toastContext";
import { usePageTitle } from "../components/usePageTitle";
import { ErrorState, ForbiddenState, LoadFailedBanner, LoadingState } from "../shell/States";
import { ReadOnlyNotice } from "./ListScreen";
import type { RecordForm } from "./recordForm";
import type { Loaded } from "./useLoad";

/** "12" gives 12; anything the API would not accept as an id gives null. */
export function parseRecordId(raw: string | undefined): number | null {
  const id = raw !== undefined && /^[1-9]\d*$/.test(raw) ? Number(raw) : null;
  return id !== null && Number.isSafeInteger(id) ? id : null;
}

/** Back to the list the user came from, with its filters and page. */
export function useBackToList(path: string): (saved: boolean) => void {
  const navigate = useNavigate();
  const location = useLocation();
  const list = (location.state as { list?: unknown } | null)?.list;
  return (saved) => {
    void navigate(`${path}${typeof list === "string" ? list : ""}`, saved ? { state: { saved: true } } : {});
  };
}

export function CreateOnly({ children }: { children: React.ReactNode }): React.JSX.Element {
  const { state } = useAuth();
  return canEditData(state.user?.role ?? null) ? <>{children}</> : <ForbiddenState />;
}

interface RecordLoaderProps<T> {
  loaded: Loaded<T>;
  titleKey: ParseKeys;
  children: (data: T) => React.ReactNode;
}

/** Loads what a form needs. Once the form is on screen a later load never takes it (and its edits) away. */
export function RecordLoader<T>({ loaded, titleKey, children }: RecordLoaderProps<T>): React.JSX.Element {
  const { t } = useTranslation();
  usePageTitle(titleKey);
  const { data, error, reload } = loaded;
  if (data !== null) {
    return <>{children(data)}</>;
  }
  if (isApiError(error) && (error.status === 403 || error.status === 404)) {
    return <ErrorState error={error} />;
  }
  return (
    <>
      <h1>{t(titleKey)}</h1>
      {error === null ? <LoadingState /> : <LoadFailedBanner error={error} onRetry={reload} />}
    </>
  );
}

interface RecordScreenProps<Values extends object> {
  titleKey: ParseKeys;
  form: RecordForm<Values>;
  onLeave: () => void;
  /** The fields. `disabled` for roles that may only look. */
  children: (disabled: boolean) => React.ReactNode;
}

/** Create, edit or read-only form of one record (flows.md "Forms"). */
export function RecordScreen<Values extends object>({ titleKey, form, onLeave, children }: RecordScreenProps<Values>): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useAuth();
  const online = useOnline();
  const [leaving, setLeaving] = useState(false);
  usePageTitle(titleKey);
  const canEdit = canEditData(state.user?.role ?? null);
  const { failure, busy, refused } = form;
  const { version } = failure;
  const summary = useRef<HTMLDivElement>(null);
  const banner = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (version > 0) {
      banner.current?.focus();
    }
  }, [version]);
  useEffect(() => {
    if (refused > 0) {
      summary.current?.focus();
    }
  }, [refused]);

  const leave = (): void => {
    if (form.dirty) {
      setLeaving(true);
    } else {
      onLeave();
    }
  };

  return (
    <>
      <p className="crumb">
        <button type="button" className="btn btn-quiet" onClick={leave}>
          <Icon name="arrow_back" />
          {t("common.back")}
        </button>
      </p>
      <h1>{t(titleKey)}</h1>
      <ReadOnlyNotice />
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (canEdit) {
            void form.submit();
          }
        }}
      >
        <FormSummary ref={summary} items={form.summary} />
        {failure.error === null ? null : (
          <ErrorBanner ref={banner} id="form-error" error={failure.error}>
            {form.other.map((text) => (
              <p key={text}>{text}</p>
            ))}
          </ErrorBanner>
        )}
        {canEdit ? <p className="hint">{t("common.required_hint")}</p> : null}
        {children(!canEdit)}
        {canEdit ? (
          <div className="actions">
            {/* Offline it looks unavailable but still answers with the network error (flows.md "Offline"). */}
            <button type="submit" className="btn btn-primary" aria-disabled={busy || failure.blocked || !online ? true : undefined}>
              {busy ? t("common.saving") : t("common.save")}
            </button>
            <button type="button" className="btn" onClick={leave}>
              {t("common.cancel")}
            </button>
          </div>
        ) : null}
      </form>
      {leaving ? (
        <ConfirmDialog
          title={t("dialog.unsaved_title")}
          body={t("dialog.unsaved_body")}
          confirmLabel={t("dialog.discard")}
          cancelLabel={t("dialog.keep_editing")}
          onConfirm={onLeave}
          onCancel={() => {
            setLeaving(false);
          }}
        />
      ) : null}
    </>
  );
}

/** Toast plus the way back, after a save. */
export function useSaved(path: string): { onSaved: () => void; onLeave: () => void } {
  const toast = useToast();
  const back = useBackToList(path);
  const onScreen = useRef(false);
  useEffect(() => {
    onScreen.current = true;
    return () => {
      onScreen.current = false;
    };
  }, []);
  return {
    onSaved: () => {
      toast("common.saved");
      if (onScreen.current) {
        back(true); // a late answer must not move whoever is on another page by now (S2-08 review F7)
      }
    },
    onLeave: () => {
      back(false);
    },
  };
}
