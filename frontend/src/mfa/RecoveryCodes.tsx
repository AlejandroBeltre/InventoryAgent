import type React from "react";
import { useRef } from "react";
import { useTranslation } from "react-i18next";

import { Banner } from "../components/Banner";
import { Icon } from "../components/Icon";
import { useToast } from "../components/toastContext";
import { copyText } from "./copyText";

const FILE_NAME = "recovery-codes.txt";

function download(text: string): void {
  const url = URL.createObjectURL(new Blob([`${text}\n`], { type: "text/plain" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = FILE_NAME;
  link.click();
  URL.revokeObjectURL(url);
}

/** The codes, shown once, with Copy, Download and Print. They live only in the caller's state. */
export function RecoveryCodes({ codes }: { codes: string[] }): React.JSX.Element {
  const { t } = useTranslation();
  const toast = useToast();
  const listRef = useRef<HTMLOListElement>(null);
  const text = codes.join("\n");
  return (
    <>
      <Banner kind="warning">
        <p>{t("mfa.codes_once")}</p>
      </Banner>
      <ol className="codes" ref={listRef}>
        {codes.map((code) => (
          <li key={code}>{code}</li>
        ))}
      </ol>
      <div className="actions">
        <button
          type="button"
          className="btn"
          onClick={() => {
            void copyText(text, listRef.current).then((copied) => {
              if (copied) {
                toast("mfa.copied");
              }
            });
          }}
        >
          <Icon name="content_copy" />
          {t("mfa.copy_all")}
        </button>
        <button
          type="button"
          className="btn"
          onClick={() => {
            download(text);
          }}
        >
          <Icon name="download" />
          {t("mfa.codes_download")}
        </button>
        <button
          type="button"
          className="btn"
          onClick={() => {
            window.print();
          }}
        >
          <Icon name="print" />
          {t("mfa.codes_print")}
        </button>
      </div>
    </>
  );
}
