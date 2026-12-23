import type React from "react";
import { forwardRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { Icon } from "./Icon";

export interface FieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string | string[] | null;
  hint?: string | null;
  required?: boolean;
  autoComplete?: string;
  inputMode?: "text" | "numeric" | "email";
  readOnly?: boolean;
  maxLength?: number;
  autoFocus?: boolean;
}

function describedBy(id: string, hint: string | null | undefined, error: string | string[] | null | undefined): string | undefined {
  const ids = [hint ? `${id}-hint` : null, hasError(error) ? `${id}-error` : null].filter((x): x is string => x !== null);
  return ids.length > 0 ? ids.join(" ") : undefined;
}

function hasError(error: string | string[] | null | undefined): boolean {
  return Array.isArray(error) ? error.length > 0 : Boolean(error);
}

function Label({ id, label, required }: { id: string; label: string; required?: boolean }): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <label htmlFor={id}>
      {label}
      {required === true ? (
        <>
          {" "}
          <span className="req" aria-hidden="true">
            *
          </span>
          <span className="sr-only"> ({t("a11y.required")})</span>
        </>
      ) : null}
    </label>
  );
}

function Messages({ id, hint, error }: { id: string; hint?: string | null; error?: string | string[] | null }): React.JSX.Element {
  return (
    <>
      {hint ? (
        <p className="hint" id={`${id}-hint`}>
          {hint}
        </p>
      ) : null}
      {hasError(error) ? (
        <div id={`${id}-error`}>
          {(Array.isArray(error) ? error : [error]).map((message) => (
            <p className="err" key={message}>
              {message}
            </p>
          ))}
        </div>
      ) : null}
    </>
  );
}

/** Text input with its label, hint and error wired together (components.md: text input). */
export const TextField = forwardRef<HTMLInputElement, FieldProps>(function TextField(props, ref) {
  const { id, label, value, onChange, error, hint, required, autoComplete, inputMode, readOnly, maxLength, autoFocus } = props;
  return (
    <div className="field">
      <Label id={id} label={label} required={required} />
      <input
        ref={ref}
        id={id}
        className="input"
        type="text"
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        aria-invalid={hasError(error) ? true : undefined}
        aria-required={required === true ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
        autoComplete={autoComplete}
        inputMode={inputMode}
        readOnly={readOnly}
        maxLength={maxLength}
        autoFocus={autoFocus}
        autoCapitalize="none"
        spellCheck={false}
      />
      <Messages id={id} hint={hint} error={error} />
    </div>
  );
});

/** Password input with the Material Symbols eye toggle (constant aria-label, aria-pressed, tooltip names the next action). */
export const PasswordField = forwardRef<HTMLInputElement, FieldProps>(function PasswordField(props, ref) {
  const { id, label, value, onChange, error, hint, required, autoComplete, autoFocus } = props;
  const { t } = useTranslation();
  const [shown, setShown] = useState(false);
  return (
    <div className="field">
      <Label id={id} label={label} required={required} />
      <div className="pwwrap">
        <input
          ref={ref}
          id={id}
          className="input"
          type={shown ? "text" : "password"}
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
          }}
          aria-invalid={hasError(error) ? true : undefined}
          aria-required={required === true ? true : undefined}
          aria-describedby={describedBy(id, hint, error)}
          autoComplete={autoComplete}
          autoFocus={autoFocus}
          autoCapitalize="none"
          spellCheck={false}
        />
        <button
          type="button"
          className="btn btn-icon"
          aria-label={t("a11y.show_password")}
          aria-pressed={shown}
          title={shown ? t("a11y.hide_password") : t("a11y.show_password")}
          onClick={() => {
            setShown((current) => !current);
          }}
        >
          <Icon name={shown ? "visibility_off" : "visibility"} />
        </button>
      </div>
      <Messages id={id} hint={hint} error={error} />
    </div>
  );
});

export interface SummaryItem {
  fieldId: string;
  label: string;
  message: string;
}

/** Error summary shown on submit (components.md: form block). Focus moves to it. */
export const FormSummary = forwardRef<HTMLDivElement, { items: SummaryItem[] }>(function FormSummary({ items }, ref) {
  const { t } = useTranslation();
  if (items.length === 0) {
    return null;
  }
  return (
    <div className="banner banner-danger" id="error-summary" tabIndex={-1} role="alert" aria-label={t("a11y.error_summary")} ref={ref}>
      <Icon name="error" className="ico" />
      <div>
        <h3>{t("common.error_summary_title", { count: items.length })}</h3>
        <ul>
          {items.map((item) => (
            <li key={item.fieldId}>
              <a
                href={`#${item.fieldId}`}
                onClick={(event) => {
                  event.preventDefault();
                  document.getElementById(item.fieldId)?.focus();
                }}
              >
                {item.label}
              </a>
              : {item.message}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
});
