import type { ParseKeys } from "i18next";
import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate, useParams } from "react-router";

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
import { ErrorState, ForbiddenState, LoadFailedBanner, LoadingState, NotFoundState } from "../shell/States";
import { ReadOnlyNotice } from "./ListScreen";
import type { RecordForm } from "./recordForm";
import { useLoad, type Loaded } from "./useLoad";

/** "12" gives 12; anything the API would not accept as an id gives null. */
export function parseRecordId(raw: string | undefined): number | null {
  const id = raw !== undefined && /^[1-9]\d*$/.test(raw) ? Number(raw) : null;
  return id !== null && Number.isSafeInteger(id) ? id : null;
}

/** Back to the list the user came from, with its filters and page. `search` names a list among several ("?tab=counts"). */
export function useBackToList(path: string, search = ""): (saved: boolean) => void {
  const navigate = useNavigate();
  const location = useLocation();
  const list = (location.state as { list?: unknown } | null)?.list;
  return (saved) => {
    void navigate(`${path}${typeof list === "string" ? list : search}`, saved ? { state: { saved: true } } : {});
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

interface RecordFormBodyProps<Values extends object> {
  form: RecordForm<Values>;
  onCancel: () => void;
  /** The fields. `disabled` for roles that may only look. */
  children: (disabled: boolean) => React.ReactNode;
}

/** The form of one record: problems, fields, Save and Cancel (flows.md "Forms"). */
export function RecordFormBody<Values extends object>({ form, onCancel, children }: RecordFormBodyProps<Values>): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useAuth();
  const online = useOnline();
  const canEdit = canEditData(state.user?.role ?? null);
  const { failure, busy, refused, idPrefix } = form;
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

  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (canEdit) {
          void form.submit();
        }
      }}
    >
      <FormSummary ref={summary} id={`${idPrefix}-errors`} items={form.summary} />
      {failure.error === null ? null : (
        <ErrorBanner ref={banner} id={`${idPrefix}-failure`} error={failure.error}>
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
          <button type="button" className="btn" onClick={onCancel}>
            {t("common.cancel")}
          </button>
        </div>
      ) : null}
    </form>
  );
}

/** Leaving a form with unsaved changes asks first. Render `question` next to the form. */
export function useLeave(form: { dirty: boolean }, onLeave: () => void): { leave: () => void; question: React.JSX.Element | null } {
  const { t } = useTranslation();
  const [asking, setAsking] = useState(false);
  return {
    leave: () => {
      if (form.dirty) {
        setAsking(true);
      } else {
        onLeave();
      }
    },
    question: asking ? (
      <ConfirmDialog
        title={t("dialog.unsaved_title")}
        body={t("dialog.unsaved_body")}
        confirmLabel={t("dialog.discard")}
        cancelLabel={t("dialog.keep_editing")}
        onConfirm={onLeave}
        onCancel={() => {
          setAsking(false);
        }}
      />
    ) : null,
  };
}

interface RecordScreenProps<Values extends object> {
  titleKey: ParseKeys;
  form: RecordForm<Values>;
  onLeave: () => void;
  /** Between the heading and the form. */
  notice?: React.ReactNode;
  /** Under the form, not part of it. */
  section?: React.ReactNode;
  children: RecordFormBodyProps<Values>["children"];
}

/** Create, edit or read-only page of one record (flows.md "Forms"). */
export function RecordScreen<Values extends object>({ titleKey, form, onLeave, notice, section, children }: RecordScreenProps<Values>): React.JSX.Element {
  const { t } = useTranslation();
  const { leave, question } = useLeave(form, onLeave);
  usePageTitle(titleKey);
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
      {notice}
      <RecordFormBody form={form} onCancel={leave}>
        {children}
      </RecordFormBody>
      {section}
      {question}
    </>
  );
}

/** Toast plus the way back, after a save. */
export function useSaved(path: string, search?: string): { onSaved: () => void; onLeave: () => void } {
  const toast = useToast();
  const back = useBackToList(path, search);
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

interface NewRecordProps<Choices> {
  titleKey: ParseKeys;
  /** What the form offers to choose from. Keep it stable (module level). */
  loadChoices: (signal: AbortSignal) => Promise<Choices>;
  children: (choices: Choices) => React.ReactNode;
}

/** The "New" page of a record type: only for those who may edit. */
export function NewRecord<Choices>(props: NewRecordProps<Choices>): React.JSX.Element {
  return (
    <CreateOnly>
      <NewRecordForm {...props} />
    </CreateOnly>
  );
}

function NewRecordForm<Choices>({ titleKey, loadChoices, children }: NewRecordProps<Choices>): React.JSX.Element {
  return (
    <RecordLoader loaded={useLoad(loadChoices)} titleKey={titleKey}>
      {children}
    </RecordLoader>
  );
}

interface ExistingRecordProps<Row, Choices> {
  titleKey: ParseKeys;
  /** Both stable (module level). */
  get: (id: number, signal?: AbortSignal) => Promise<Row>;
  loadChoices?: (signal: AbortSignal) => Promise<Choices>;
  /** `choices` is null for a role that may only look: the form then shows just what the record has. */
  children: (row: Row, choices: Choices | null) => React.ReactNode;
}

/** The page of the record in the URL. */
export function ExistingRecord<Row, Choices = null>(props: ExistingRecordProps<Row, Choices>): React.JSX.Element {
  const id = parseRecordId(useParams()["id"]);
  return id === null ? <NotFoundState /> : <ExistingRecordForm key={id} id={id} {...props} />;
}

function ExistingRecordForm<Row, Choices>({ id, titleKey, get, loadChoices, children }: ExistingRecordProps<Row, Choices> & { id: number }): React.JSX.Element {
  const { state } = useAuth();
  const canEdit = canEditData(state.user?.role ?? null);
  const loaded = useLoad(
    useCallback((signal: AbortSignal) => Promise.all([get(id, signal), canEdit && loadChoices !== undefined ? loadChoices(signal) : null]), [id, get, loadChoices, canEdit]),
  );
  return (
    <RecordLoader loaded={loaded} titleKey={titleKey}>
      {([row, choices]) => children(row, choices)}
    </RecordLoader>
  );
}
