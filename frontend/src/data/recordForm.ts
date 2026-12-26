import type { ParseKeys, TFunction } from "i18next";
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { endsSession } from "../api/client";
import { IDENTITY_CHANGED, isApiError } from "../api/errors";
import type { SummaryItem } from "../components/Field";
import { useFailure, type FailureState } from "../components/useFailure";

/** A problem found in the browser (a copy key, so it follows a language change) or the server's own words. */
export type FieldMessage = { key: ParseKeys; values?: Record<string, number> } | { text: string };
export type FieldErrors<Name extends string> = Partial<Record<Name, FieldMessage[]>>;

export function messageText(t: TFunction, message: FieldMessage): string {
  return "text" in message ? message.text : t(message.key, message.values ?? {});
}

interface ServerProblems<Name extends string> {
  fields: FieldErrors<Name>;
  /** Problems with no field of this form to sit under. Shown in the banner, never dropped. */
  other: string[];
}

/** `errors` of a 400 invalid_request: {field: [{message, code}]}, in the request language. */
export function serverProblems<Name extends string>(error: unknown, names: readonly Name[]): ServerProblems<Name> | null {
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
    const field = names.find((known) => known === name);
    if (field === undefined) {
      result.other.push(...texts);
    } else {
      result.fields[field] = texts.map((text) => ({ text }));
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

interface RecordFormOptions<Values extends object> {
  initial: Values;
  /** Label of every field, in screen order. */
  labels: Readonly<Record<keyof Values & string, ParseKeys>>;
  validate: (values: Values) => FieldErrors<keyof Values & string>;
  /** Fields judged together: changing one clears the messages of all of them. */
  linked?: readonly (keyof Values & string)[];
  save: (values: Values, initial: Values) => Promise<unknown>;
  onSaved: () => void;
}

export interface RecordForm<Values extends object> {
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
  const { labels, validate, linked, save, onSaved } = options;
  const { t } = useTranslation();
  const [initial] = useState(options.initial);
  const [values, setValues] = useState(initial);
  const [errors, setErrors] = useState<FieldErrors<Name>>({});
  const [other, setOther] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(0);
  const failure = useFailure();
  const names = Object.keys(labels) as Name[];

  const fieldId = (name: Name): string => `field-${name}`;
  const errorsOf = (name: Name): string[] => (errors[name] ?? []).map((message) => messageText(t, message));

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
    if (names.some((name) => found[name] !== undefined)) {
      refuse(found);
      return;
    }
    setErrors({});
    setBusy(true);
    try {
      await save(values, initial);
    } catch (problem) {
      const server = serverProblems(problem, names);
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
