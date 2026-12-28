import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import { generateProposals, listProposals } from "../api/proposals";
import { ErrorBanner } from "../components/Banner";
import { Dialog } from "../components/Dialog";
import { Icon } from "../components/Icon";
import { useToast } from "../components/toastContext";
import { useFailure } from "../components/useFailure";
import { useLoad } from "../data/useLoad";
import { LoadFailedBanner } from "../shell/States";

interface GenerateButtonProps {
  onGenerated: () => void;
  /** After every answer, a refusal included. */
  onSettled: () => void;
}

/** Generate proposals, after a question: it makes the member the creator and cancels those that wait. */
export function GenerateButton({ onGenerated, onSettled }: GenerateButtonProps): React.JSX.Element {
  const { t } = useTranslation();
  const online = useOnline();
  const [asking, setAsking] = useState(false);
  return (
    <>
      <button
        type="button"
        className="btn btn-primary"
        aria-disabled={online ? undefined : true}
        onClick={() => {
          if (online) {
            setAsking(true);
          }
        }}
      >
        <Icon name="play_arrow" />
        {t("proposal.generate")}
      </button>
      {asking ? (
        <GenerateDialog
          onClose={() => {
            setAsking(false);
          }}
          onGenerated={onGenerated}
          onSettled={onSettled}
        />
      ) : null}
    </>
  );
}

function GenerateDialog({ onClose, onGenerated, onSettled }: GenerateButtonProps & { onClose: () => void }): React.JSX.Element {
  const { t } = useTranslation();
  const online = useOnline();
  const toast = useToast();
  const failure = useFailure();
  const [busy, setBusy] = useState(false);
  const banner = useRef<HTMLDivElement>(null);
  const waiting = useLoad(useCallback((signal: AbortSignal) => listProposals({ waiting: true, page_size: 1 }, signal), []));
  // Nothing is cancelled before the member was told how many.
  const off = busy || !online || failure.blocked || waiting.data === null || waiting.error !== null;

  useEffect(() => {
    if (failure.version > 0) {
      banner.current?.focus();
    }
  }, [failure.version]);

  const generate = async (): Promise<void> => {
    failure.clear();
    setBusy(true);
    try {
      const run = await generateProposals();
      // They exist now. Without their number there is only no toast: the page shows the result.
      const made = await listProposals({ run: run.id, page_size: 1 }).catch(() => null);
      if (made !== null) {
        toast("proposal.generated", { count: made.count });
      }
      onClose();
      onGenerated();
    } catch (error) {
      failure.set(error);
      setBusy(false);
    }
    onSettled();
  };
  const close = (): void => {
    if (!busy) {
      onClose();
    }
  };

  return (
    <Dialog titleId="generate-title" initialFocusId="generate-cancel" alert onClose={close}>
      <h2 id="generate-title">{t("proposal.generate_title")}</h2>
      <p>{t("proposal.generate_body")}</p>
      {waiting.error === null ? null : <LoadFailedBanner error={waiting.error} onRetry={waiting.reload} />}
      {waiting.data === null || waiting.data.count === 0 ? null : (
        <p>
          <b>{t("proposal.generate_cancels", { count: waiting.data.count })}</b>
        </p>
      )}
      {failure.error === null ? null : <ErrorBanner ref={banner} id="generate-error" error={failure.error} />}
      <div className="actions">
        <button type="button" className="btn" id="generate-cancel" aria-disabled={busy ? true : undefined} onClick={close}>
          {t("common.cancel")}
        </button>
        <button
          type="button"
          className="btn btn-primary"
          aria-disabled={off ? true : undefined}
          onClick={() => {
            if (!off) {
              void generate();
            }
          }}
        >
          {t("proposal.generate")}
        </button>
      </div>
    </Dialog>
  );
}
