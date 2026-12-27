import type { ParseKeys, TFunction } from "i18next";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { endsSession } from "../api/client";
import { IDENTITY_CHANGED, isApiError, NetworkError } from "../api/errors";
import type { SummaryItem } from "../components/Field";
import { formatDecimal } from "../i18n/decimals";
import type { Language } from "../i18n/language";
import { useLanguage } from "../i18n/useLanguage";
import { useToast } from "../components/toastContext";
import { useFailure, type FailureState } from "../components/useFailure";
import { useOnScreen } from "./useOnScreen";

/** A problem found in the browser (a copy key, so it follows a language change) or the server's own words. */
export type FieldMessage = { key: ParseKeys; values?: Record<string, number | { decimal: string }> } | { text: string };
export type FieldErrors<Name extends string> = Partial<Record<Name, FieldMessage[]>>;

export function messageText(t: TFunction, language: Language, message: FieldMessage): string {
  if ("text" in message) {
    return message.text;
  }
  const values = Object.entries(message.values ?? {}).map(([name, value]) => [name, typeof value === "number" ? value : formatDecimal(value.decimal, language)]);
  return t(message.key, Object.fromEntries(values) as Record<string, string | number>);
}

/** A half-typed date reads as "" in the browser: without this an unfinished date would be saved as none. */
function isUnreadable(id: string): boolean {
  const input = document.getElementById(id);
  return input instanceof HTMLInputElement && input.validity.badInput;
}

interface ServerProblems<Name extends string> {
  fields: FieldErrors<Name>;
  /** Problems with no field of this form to sit under. Shown in the banner, never dropped. */
  other: string[];
}

/**
 * `errors` of a 400 invalid_request: {field: [{message, code}]}, in the request language.
 * A duplicate of several fields together names none of them: it goes under `uniqueField`.
 */
export function serverProblems<Name extends string>(error: unknown, names: readonly Name[], uniqueField?: Name): ServerProblems<Name> | null {
  if (!isApiError(error) || error.code !== "invalid_request") {
    return null;
  }
  const errors = error.body["errors"];
  const result: ServerProblems<Name> = { fields: {}, other: [] };
  if (typeof errors !== "object" || errors === null || Array.isArray(errors)) {
    return result;
  }
  for (const [name, list] of Object.entries(errors)) {
    const texts = (Array.isArray(list) ? (list as unknown[]) : [list]).map((entry) => {
      const message = typeof entry === "object" && entry !== null ? (entry as { message?: unknown }).message : entry;
      return typeof message === "string" ? message : JSON.stringify(entry);
    });
    const duplicate = Array.isArray(list) && list.length > 0 && (list as unknown[]).every((entry) => (entry as { code?: unknown } | null)?.code === "unique");
    const field = names.find((known) => known === name) ?? (name === "non_field_errors" && duplicate ? uniqueField : undefined);
    if (field === undefined) {
      result.other.push(...texts);
    } else {
      result.fields[field] = [...(result.fields[field] ?? []), ...texts.map((text) => ({ text }))];
    }
  }
  return result;
}

export function checkText(value: string, max: number): FieldMessage[] | undefined {
  if (value.trim() === "") {
    return [{ key: "val.required" }];
  }
  // Code points, like the server. The input has no maxLength: a paste would be cut without a word.
  return [...value].length > max ? [{ key: "val.max_length", values: { max } }] : undefined;
}

/**
 * No answer from the application itself: the connection broke, or a gateway gave up waiting. It may
 * have been saved, so nothing may claim that it was not (S2-08 review H1).
 */
function isUnanswered(problem: unknown): boolean {
  return problem instanceof NetworkError || (isApiError(problem) && problem.status >= 502);
}

interface RecordFormOptions<Values extends object> {
  initial: Values;
  /** Label of every field, in screen order. */
  labels: Readonly<Record<keyof Values & string, ParseKeys>>;
  validate: (values: Values) => FieldErrors<keyof Values & string>;
  /** Fields judged together: changing one clears the messages of all of them. */
  linked?: readonly (keyof Values & string)[];
  save: (values: Values, initial: Values) => Promise<unknown>;
  /** Where the server's "already exists" goes when it is about several fields together. */
  uniqueField?: keyof Values & string;
  /** Start of the field ids. Needed when two forms are on the page at once. */
  idPrefix?: string;
  onSaved: () => void;
}

export interface RecordForm<Values extends object> {
  idPrefix: string;
  values: Values;
  set: <Name extends keyof Values & string>(name: Name, value: Values[Name]) => void;
  /** Messages under one field. */
  errorsOf: (name: keyof Values & string) => string[];
  fieldId: (name: keyof Values & string) => string;
  summary: SummaryItem[];
  /** Increases each time a submit is refused: focus the summary when it changes. */
  refused: number;
  failure: FailureState;
  /** Server problems that belong to no field. */
  other: string[];
  dirty: boolean;
  busy: boolean;
  submit: () => Promise<void>;
}

/** State of a create or edit form: validation on submit, server problems, focus, unsaved changes. */
export function useRecordForm<Values extends object>(options: RecordFormOptions<Values>): RecordForm<Values> {
  type Name = keyof Values & string;
  const { labels, validate, linked, uniqueField, save, onSaved, idPrefix = "field" } = options;
  const { t } = useTranslation();
  const { language } = useLanguage();
  const [initial] = useState(options.initial);
  const [values, setValues] = useState(initial);
  const [errors, setErrors] = useState<FieldErrors<Name>>({});
  const [other, setOther] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(0);
  const failure = useFailure();
  const toast = useToast();
  const onScreen = useOnScreen();
  const names = Object.keys(labels) as Name[];

  const fieldId = (name: Name): string => `${idPrefix}-${name}`;
  const errorsOf = (name: Name): string[] => (errors[name] ?? []).map((message) => messageText(t, language, message));

  const refuse = (found: FieldErrors<Name>): void => {
    setErrors(found);
    setRefused((count) => count + 1);
  };

  const submit = async (): Promise<void> => {
    if (busy || failure.blocked) {
      return;
    }
    failure.clear();
    setOther([]);
    const found = validate(values);
    for (const name of names) {
      if (isUnreadable(fieldId(name))) {
        found[name] = [{ key: "val.date_invalid" }];
      }
    }
    if (names.some((name) => found[name] !== undefined)) {
      refuse(found);
      return;
    }
    setErrors({});
    setBusy(true);
    try {
      await save(values, initial);
    } catch (problem) {
      if (!onScreen.current) {
        // The form that would say it is gone (S2-08 review G2).
        toast(isUnanswered(problem) ? "err.network_error" : "toast.save_failed");
        return;
      }
      const server = serverProblems(problem, names, uniqueField);
      if (server !== null && Object.keys(server.fields).length > 0) {
        refuse(server.fields);
      }
      if (server === null || server.other.length > 0 || Object.keys(server.fields).length === 0) {
        setOther(server?.other ?? []);
        // When the session ended the sign-in dialog says so; the form stays as it is. After a change
        // of session no dialog may be left to say it, so the form does.
        if (!endsSession(problem) || (isApiError(problem) && problem.code === IDENTITY_CHANGED)) {
          failure.set(problem);
        }
      }
      setBusy(false);
      return;
    }
    setBusy(false);
    onSaved();
  };

  return {
    idPrefix,
    values,
    set: (name, value) => {
      setValues((current) => ({ ...current, [name]: value }));
      const clear: readonly Name[] = linked?.includes(name) === true ? linked : [name];
      setErrors((current) => Object.fromEntries(Object.entries(current).filter(([key]) => !clear.includes(key as Name))) as FieldErrors<Name>);
    },
    errorsOf,
    fieldId,
    summary: names
      .filter((name) => errors[name] !== undefined)
      .map((name) => ({ fieldId: fieldId(name), label: t(labels[name] as ParseKeys), message: errorsOf(name).join(" ") })),
    refused,
    failure,
    other,
    dirty: names.some((name) => values[name] !== initial[name]),
    busy,
    submit,
  };
}
