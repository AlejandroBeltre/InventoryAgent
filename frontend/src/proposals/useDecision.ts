import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { isApiError } from "../api/errors";
import { approveProposal, rejectProposal } from "../api/proposals";
import type { ProposalDetail } from "../api/types";
import { useToast } from "../components/toastContext";
import { useFailure, type FailureState } from "../components/useFailure";
import { formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";

export type Verdict = "approve" | "reject";

/** The API's limit (backend/proposals/models.py REASON_LENGTH), in characters as Python counts them. */
export const REASON_LENGTH = 1000;

/** Something else is stored than the screen shows. The reader asks for it, so that they notice. */
export const OUTDATED_CODES: ReadonlySet<string> = new Set(["proposal_changed", "risk_changed"]);
/** Nothing about the proposal changed: another try may work. */
const RETRY_CODES: ReadonlySet<string> = new Set(["proposal_busy", "rate_limited"]);

/** The API takes one text to approve: a justification for a high-risk order, a reason for any other. */
export function needsJustification(proposal: ProposalDetail): boolean {
  return proposal.risk_severity === "HIGH";
}

export interface Decision {
  /** What is being decided: its dialog is open. */
  verdict: Verdict | null;
  open: (verdict: Verdict) => void;
  cancel: () => void;
  /** Kept when a dialog closes without a decision, one for each verdict. */
  text: string;
  setText: (text: string) => void;
  problem: string | null;
  submit: () => void;
  busy: boolean;
  /** The API wants a new code first. The decision is sent again after it. */
  proving: boolean;
  proved: () => void;
  /** Why the last try decided nothing. */
  failure: FailureState;
  showCurrent: () => void;
}

/**
 * Approve or reject what is on the screen: the request names the hash of the contents, and to
 * approve the revision of the checks. The server decides whether it counts; nothing here does.
 */
export function useDecision(proposal: ProposalDetail, reload: () => void): Decision {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const toast = useToast();
  const failure = useFailure();
  const [verdict, setVerdict] = useState<Verdict | null>(null);
  const [texts, setTexts] = useState<Record<Verdict, string>>({ approve: "", reject: "" });
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [proving, setProving] = useState(false);
  /** Rises when the page starts over: after a decision, or when the current version was asked for. */
  const [restarts, setRestarts] = useState(0);
  const text = verdict === null ? "" : texts[verdict];

  useEffect(() => {
    if (restarts > 0) {
      document.getElementById("main")?.focus();
    }
  }, [restarts]);

  const send = async (chosen: Verdict): Promise<void> => {
    const written = texts[chosen].trim();
    const { id, content_hash, revision } = proposal;
    setBusy(true);
    try {
      await (chosen === "approve" ? approveProposal(id, { ...(needsJustification(proposal) ? { justification: written } : { reason: written }), content_hash, revision }) : rejectProposal(id, { reason: written, content_hash }));
      setVerdict(null);
      setTexts({ approve: "", reject: "" });
      toast(chosen === "approve" ? "proposal.approved_toast" : "proposal.rejected_toast");
      setRestarts((current) => current + 1);
      reload();
    } catch (error) {
      const refused = fieldMessage(error);
      if (isApiError(error) && error.code === "step_up_required") {
        setProving(true);
      } else if (refused !== null) {
        setProblem(refused);
      } else {
        setVerdict(null);
        failure.set(error);
        if (isApiError(error) && !OUTDATED_CODES.has(error.code) && !RETRY_CODES.has(error.code) && error.status < 500) {
          reload(); // expired, decided by a colleague, or no longer allowed: show what is true now
        }
      }
    } finally {
      setBusy(false);
    }
  };

  return {
    verdict,
    open: (chosen) => {
      failure.clear();
      setProblem(null);
      setVerdict(chosen);
    },
    cancel: () => {
      if (!busy) {
        setProving(false);
        setVerdict(null);
      }
    },
    text,
    setText: (next) => {
      if (verdict !== null) {
        setTexts((current) => ({ ...current, [verdict]: next }));
      }
    },
    problem,
    submit: () => {
      if (verdict === null || busy) {
        return;
      }
      const length = [...text.trim()].length;
      const found = length === 0 ? t("val.required") : length > REASON_LENGTH ? t("val.max_length", { max: formatNumber(REASON_LENGTH, language) }) : null;
      setProblem(found);
      if (found === null) {
        void send(verdict);
      }
    },
    busy,
    proving,
    proved: () => {
      setProving(false);
      if (verdict !== null) {
        void send(verdict);
      }
    },
    failure,
    showCurrent: () => {
      failure.clear();
      setRestarts((current) => current + 1);
      reload();
    },
  };
}

/** What the API says about the text, or null when the refusal is about something else. */
function fieldMessage(error: unknown): string | null {
  if (!isApiError(error) || error.code !== "invalid_request") {
    return null;
  }
  const errors = error.body["errors"] as Record<string, { message?: unknown }[] | undefined> | undefined;
  const message = (errors?.["reason"] ?? errors?.["justification"])?.[0]?.message;
  return typeof message === "string" ? message : null;
}
