import type React from "react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";

const LENGTH = 6;

interface DigitsInputProps {
  /** Called with the digits typed so far; six digits are a complete code. */
  onChange: (code: string) => void;
  /** Called when the sixth digit is in: submits without the button. */
  onComplete: (code: string) => void;
  invalid?: boolean;
  disabled?: boolean;
  describedBy?: string;
  autoFocus?: boolean;
}

/**
 * Six single-digit boxes (flows.md "Verify"). Typing moves on, Backspace on an empty box and the
 * arrows move, and a paste or a phone's one-time-code autofill fills them all. Give it a new `key`
 * to empty it.
 */
export function DigitsInput(props: DigitsInputProps): React.JSX.Element {
  const { onChange, onComplete, invalid, disabled, describedBy, autoFocus } = props;
  const { t } = useTranslation();
  const [digits, setDigits] = useState<string[]>(() => Array<string>(LENGTH).fill(""));
  const boxes = useRef<(HTMLInputElement | null)[]>([]);

  const focusBox = (index: number): void => {
    boxes.current[Math.max(0, Math.min(LENGTH - 1, index))]?.focus();
  };
  const update = (next: string[]): void => {
    setDigits(next);
    const code = next.join("");
    onChange(code);
    if (code.length === LENGTH) {
      onComplete(code);
    }
  };
  const fill = (from: number, text: string): void => {
    const next = [...digits];
    const typed = text.slice(0, LENGTH - from).split("");
    typed.forEach((digit, offset) => {
      next[from + offset] = digit;
    });
    focusBox(from + typed.length);
    update(next);
  };

  return (
    <div className="digits" role="group" aria-label={t("mfa.digit_group")} aria-describedby={describedBy}>
      {digits.map((digit, index) => (
        <input
          key={index}
          ref={(element) => {
            boxes.current[index] = element;
          }}
          className="input digit"
          inputMode="numeric"
          autoComplete={index === 0 ? "one-time-code" : "off"}
          aria-label={t("mfa.digit_label", { n: index + 1 })}
          aria-invalid={invalid === true ? true : undefined}
          value={digit}
          disabled={disabled}
          autoFocus={autoFocus === true && index === 0}
          onFocus={(event) => {
            event.target.select();
          }}
          onChange={(event) => {
            const typed = event.target.value.replace(/\D/g, "");
            if (typed === "") {
              const next = [...digits];
              next[index] = "";
              update(next);
            } else if (digit !== "" && typed.length === 2) {
              fill(index, typed.replace(digit, "")); // typed next to the digit that was there
            } else {
              fill(typed.length === LENGTH ? 0 : index, typed);
            }
          }}
          onKeyDown={(event) => {
            if (event.key === "Backspace" && digit === "" && index > 0) {
              event.preventDefault();
              const next = [...digits];
              next[index - 1] = "";
              update(next);
              focusBox(index - 1);
            } else if (event.key === "ArrowLeft") {
              event.preventDefault();
              focusBox(index - 1);
            } else if (event.key === "ArrowRight") {
              event.preventDefault();
              focusBox(index + 1);
            }
          }}
          onPaste={(event) => {
            const pasted = event.clipboardData.getData("text").replace(/\D/g, "");
            event.preventDefault();
            if (pasted !== "") {
              fill(pasted.length >= LENGTH ? 0 : index, pasted);
            }
          }}
        />
      ))}
    </div>
  );
}
