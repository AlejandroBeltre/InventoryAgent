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
  inputMode?: "text" | "numeric" | "decimal" | "email";
  readOnly?: boolean;
  disabled?: boolean;
  maxLength?: number;
  autoFocus?: boolean;
  /** Live line under the input that reads the value back; "" while there is nothing to say. */
  reads?: string;
  /** Around the input: the money sign and the name of the currency. */
  affix?: { before: string; after: string };
}

function describedBy(id: string, hint: string | null | undefined, error: string | string[] | null | undefined): string | undefined {
  const ids = [hint ? `${id}-hint` : null, hasError(error) ? `${id}-error` : null].filter((x): x is string => x !== null);
  return ids.length > 0 ? ids.join(" ") : undefined;
}

const affixId = (id: string): string => `${id}-affix`;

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
  const { id, label, value, onChange, error, hint, required, autoComplete, inputMode, readOnly, disabled, maxLength, autoFocus, reads, affix } = props;
  const described = [affix === undefined ? undefined : affixId(id), describedBy(id, hint, error)].filter((part) => part !== undefined).join(" ");
  const input = (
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
      aria-describedby={described === "" ? undefined : described}
      autoComplete={autoComplete}
      inputMode={inputMode}
      readOnly={readOnly}
      disabled={disabled}
      maxLength={maxLength}
      autoFocus={autoFocus}
      autoCapitalize="none"
      spellCheck={false}
    />
  );
  return (
    <div className="field">
      <Label id={id} label={label} required={required} />
      {affix === undefined ? (
        input
      ) : (
        <div className="affix">
          <span aria-hidden="true">{affix.before}</span>
          {input}
          <small id={affixId(id)}>{affix.after}</small>
        </div>
      )}
      {reads === undefined ? null : (
        <p className="reads" aria-live="polite">
          {reads}
        </p>
      )}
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

type PlainFieldProps = Pick<FieldProps, "id" | "label" | "value" | "onChange" | "error" | "hint" | "required" | "disabled">;

/** Native date input; the value is ISO YYYY-MM-DD, or "" (components.md: date field). */
export function DateField({ id, label, value, onChange, error, hint, required, disabled }: PlainFieldProps): React.JSX.Element {
  return (
    <div className="field">
      <Label id={id} label={label} required={required} />
      <input
        id={id}
        className="input"
        type="date"
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        disabled={disabled}
        aria-invalid={hasError(error) ? true : undefined}
        aria-required={required === true ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
      />
      <Messages id={id} hint={hint} error={error} />
    </div>
  );
}

export function TextAreaField({ id, label, value, onChange, error, hint, required, disabled }: PlainFieldProps): React.JSX.Element {
  return (
    <div className="field">
      <Label id={id} label={label} required={required} />
      <textarea
        id={id}
        className="input"
        rows={3}
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        disabled={disabled}
        aria-invalid={hasError(error) ? true : undefined}
        aria-required={required === true ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
      />
      <Messages id={id} hint={hint} error={error} />
    </div>
  );
}

export interface SelectOption {
  value: string;
  label: string;
}

export interface SelectGroup {
  label: string;
  options: SelectOption[];
}

interface SelectFieldProps extends PlainFieldProps {
  /** Text of the empty option: an em dash in forms, "All" in filters. */
  emptyLabel?: string;
  options?: SelectOption[];
  groups?: SelectGroup[];
}

function Options({ options }: { options: SelectOption[] }): React.JSX.Element {
  return (
    <>
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </>
  );
}

/** Native select, optionally grouped (components.md: select, unit select). */
export function SelectField(props: SelectFieldProps): React.JSX.Element {
  const { id, label, value, onChange, error, hint, required, disabled, emptyLabel, options, groups } = props;
  return (
    <div className="field">
      <Label id={id} label={label} required={required} />
      <select
        id={id}
        className="input"
        value={value}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        disabled={disabled}
        aria-invalid={hasError(error) ? true : undefined}
        aria-required={required === true ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
      >
        <option value="">{emptyLabel ?? "\u2014"}</option>
        <Options options={options ?? []} />
        {(groups ?? []).map((group) => (
          <optgroup key={group.label} label={group.label}>
            <Options options={group.options} />
          </optgroup>
        ))}
      </select>
      <Messages id={id} hint={hint} error={error} />
    </div>
  );
}

interface CheckboxFieldProps {
  id: string;
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  error?: string | string[] | null;
  hint?: string;
  disabled?: boolean;
}

export function CheckboxField({ id, label, checked, onChange, error, hint, disabled }: CheckboxFieldProps): React.JSX.Element {
  return (
    <div className="field">
      <div className="check">
        <input
          id={id}
          type="checkbox"
          checked={checked}
          onChange={(event) => {
            onChange(event.target.checked);
          }}
          disabled={disabled}
          aria-invalid={hasError(error) ? true : undefined}
          aria-describedby={describedBy(id, hint, error)}
        />
        <Label id={id} label={label} />
      </div>
      <Messages id={id} hint={hint} error={error} />
    </div>
  );
}

export interface SummaryItem {
  fieldId: string;
  label: string;
  message: string;
}

/** Error summary shown on submit (components.md: form block). Focus moves to it. */
export const FormSummary = forwardRef<HTMLDivElement, { id?: string; items: SummaryItem[] }>(function FormSummary({ id = "error-summary", items }, ref) {
  const { t } = useTranslation();
  if (items.length === 0) {
    return null;
  }
  return (
    <div className="banner banner-danger" id={id} tabIndex={-1} role="alert" aria-label={t("a11y.error_summary")} ref={ref}>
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
