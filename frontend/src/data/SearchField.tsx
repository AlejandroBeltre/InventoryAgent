import type React from "react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { Icon } from "../components/Icon";

export const SEARCH_DEBOUNCE_MS = 300;
/** backend/catalog/filters.py MAX_SEARCH_CHARS: a longer text is a 400. */
const MAX_SEARCH_CHARS = 100;

interface SearchFieldProps {
  id: string;
  /** The search in effect (from the URL). */
  value: string;
  placeholder: string;
  /** Wrap in useCallback: a new identity restarts the pause. */
  onSearch: (search: string) => void;
}

/** Search box that asks the server once typing pauses. */
export function SearchField({ id, value, placeholder, onSearch }: SearchFieldProps): React.JSX.Element {
  const { t } = useTranslation();
  const [text, setText] = useState(value);
  const [seen, setSeen] = useState(value);
  const [sent, setSent] = useState(value);

  if (value !== seen) {
    setSeen(value);
    if (value !== sent) {
      // Changed from outside (Clear filters, a nav link): the box follows. Our own search does not
      // overwrite what the user has typed since.
      setText(value);
      setSent(value);
    }
  }

  useEffect(() => {
    const next = text.trim();
    if (next === value) {
      return undefined;
    }
    const timer = setTimeout(() => {
      setSent(next);
      onSearch(next);
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [text, value, onSearch]);

  return (
    <div className="field grow">
      <label htmlFor={id}>{t("common.search")}</label>
      <div className="searchbox">
        <Icon name="search" />
        <input
          id={id}
          className="input"
          type="search"
          value={text}
          maxLength={MAX_SEARCH_CHARS}
          placeholder={placeholder}
          autoComplete="off"
          onChange={(event) => {
            setText(event.target.value);
          }}
        />
      </div>
    </div>
  );
}
