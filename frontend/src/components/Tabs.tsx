import type { ParseKeys } from "i18next";
import type React from "react";
import { useRef } from "react";
import { useTranslation } from "react-i18next";

export interface Tab<Id extends string> {
  id: Id;
  label: ParseKeys;
}

interface TabsProps<Id extends string> {
  label: string;
  tabs: readonly Tab<Id>[];
  current: Id;
  onChange: (id: Id) => void;
  /** Content of the current tab. */
  children: React.ReactNode;
}

/** Tab list with its panel: arrows, Home and End move the focus, Enter or Space opens the tab (components.md). */
export function Tabs<Id extends string>({ label, tabs, current, onChange, children }: TabsProps<Id>): React.JSX.Element {
  const { t } = useTranslation();
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);

  const onKeyDown = (event: React.KeyboardEvent, index: number): void => {
    const last = tabs.length - 1;
    const target = { ArrowRight: index === last ? 0 : index + 1, ArrowLeft: index === 0 ? last : index - 1, Home: 0, End: last }[event.key];
    if (target !== undefined) {
      event.preventDefault();
      buttons.current[target]?.focus();
    }
  };

  return (
    <>
      <div className="tabs" role="tablist" aria-label={label}>
        {tabs.map((tab, index) => (
          <button
            key={tab.id}
            ref={(element) => {
              buttons.current[index] = element;
            }}
            type="button"
            role="tab"
            id={`tab-${tab.id}`}
            aria-selected={tab.id === current}
            aria-controls={tab.id === current ? "tab-panel" : undefined}
            tabIndex={tab.id === current ? 0 : -1}
            onKeyDown={(event) => {
              onKeyDown(event, index);
            }}
            onClick={() => {
              if (tab.id !== current) {
                onChange(tab.id);
              }
            }}
          >
            {t(tab.label)}
          </button>
        ))}
      </div>
      <div role="tabpanel" id="tab-panel" aria-labelledby={`tab-${current}`} tabIndex={0}>
        {children}
      </div>
    </>
  );
}
