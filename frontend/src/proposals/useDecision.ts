import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { isApiError } from "../api/errors";
import { approveProposal, cancelProposal, markOrdered, rejectProposal } from "../api/proposals";
import type { CancelRequest, ProposalDetail } from "../api/types";
import { useToast } from "../components/toastContext";
import { useFailure, type FailureState } from "../components/useFailure";
import { formatNumber } from "../i18n/format";
import { useLanguage } from "../i18n/useLanguage";

export type Verdict = "approve" | "reject" | "cancel" | "place";

const NO_TEXTS: Readonly<Record<Verdict, string>> = { approve: "", reject: "", cancel: "", place: "" };
const TOASTS = { approve: "proposal.approved_toast", reject: "proposal.rejected_toast", cancel: "proposal.cancelled_toast", place: "proposal.placed_toast" } as const;

/** The API's limit (backend/proposals/models.py REASON_LENGTH), in characters as Python counts them. */
export const REASON_LENGTH = 1000;
/** The same for the order reference (REFERENCE_LENGTH). */
export const REFERENCE_LENGTH = 100;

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
  close: () => void;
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
 * Approve, reject, cancel or mark as ordered what is on the screen: the request names the hash of the
 * contents, to approve the revision of the checks, and to cancel the state. "place" records that a
 * person placed the approved order with the supplier: its text is the order reference, and it needs
 * no code. The server decides whether it counts; nothing here does.
 */
export function useDecision(proposal: ProposalDetail, reload: () => void): Decision {
  const { t } = useTranslation();
  const { language } = useLanguage();
  const toast = useToast();
  const failure = useFailure();
  /** What the failure is about. */
  const [failed, setFailed] = useState<Verdict | null>(null);
  const [verdict, setVerdict] = useState<Verdict | null>(null);
  const [texts, setTexts] = useState(NO_TEXTS);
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
    setBusy(true);
    try {
      await request(proposal, chosen, written);
      setVerdict(null);
      setTexts(NO_TEXTS);
      toast(TOASTS[chosen]);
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
        setFailed(chosen);
        failure.set(error);
        if (isApiError(error) && !OUTDATED_CODES.has(error.code) && !RETRY_CODES.has(error.code) && error.status < 500) {
          reload(); // expired, decided by a colleague, or no longer allowed: show what is true now
        }
      }
    } finally {
      setBusy(false);
    }
  };

  // The approved text of this code speaks of approving and rejecting.
  const error = (failed === "cancel" || failed === "place") && failure.error?.code === "proposal_changed" ? { ...failure.error, text: t(`err.proposal_changed_${failed}`) } : failure.error;

  return {
    verdict,
    open: (chosen) => {
      failure.clear();
      setProblem(null);
      setVerdict(chosen);
    },
    close: () => {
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
      const max = verdict === "place" ? REFERENCE_LENGTH : REASON_LENGTH;
      const found = length === 0 ? t("val.required") : length > max ? t("val.max_length", { max: formatNumber(max, language) }) : null;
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
    failure: { ...failure, error },
    showCurrent: () => {
      failure.clear();
      setRestarts((current) => current + 1);
      reload();
    },
  };
}

function request(proposal: ProposalDetail, verdict: Verdict, text: string): Promise<ProposalDetail> {
  const { id, content_hash, revision, state } = proposal;
  switch (verdict) {
    case "approve":
      return approveProposal(id, { ...(needsJustification(proposal) ? { justification: text } : { reason: text }), content_hash, revision });
    case "reject":
      return rejectProposal(id, { reason: text, content_hash });
    case "cancel":
      // The API offers it in these two states only, and refuses any other.
      return cancelProposal(id, { reason: text, content_hash, state: state as CancelRequest["state"] });
    case "place":
      return markOrdered(id, { order_reference: text, content_hash });
  }
}

/** What the API says about the text, or null when the refusal is about something else. */
function fieldMessage(error: unknown): string | null {
  if (!isApiError(error) || error.code !== "invalid_request") {
    return null;
  }
  const errors = error.body["errors"] as Record<string, { message?: unknown }[] | undefined> | undefined;
  const message = (errors?.["reason"] ?? errors?.["justification"] ?? errors?.["order_reference"])?.[0]?.message;
  return typeof message === "string" ? message : null;
}
