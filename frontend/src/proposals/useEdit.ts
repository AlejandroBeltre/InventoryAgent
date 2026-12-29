import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { endsSession } from "../api/client";
import { isApiError } from "../api/errors";
import { editProposal, type ProposalContents } from "../api/proposals";
import type { ProposalLine } from "../api/types";
import { useToast } from "../components/toastContext";
import { useFailure, type FailureState } from "../components/useFailure";
import { useOnScreen } from "../data/useOnScreen";
import { plainDecimal } from "../i18n/decimals";
import { isQuantity, quantityProblem, sameQuantity, totalOf, type QuantityProblem } from "./editRules";

export const EDIT_BUTTON = "edit-order";
export const EDIT_PROBLEMS = "edit-problems";
export const EDIT_FAILURE = "edit-failure";
export const quantityId = (line: number): string => `edit-quantity-${String(line)}`;

/** The proposal is another one now, or not for this member: the typed changes do not fit it. */
const CLOSING_STATUS: ReadonlySet<number> = new Set([403, 404, 409]);

export interface EditDraft {
  /** What the member saw when they started. A later load never changes it under their hands. */
  contents: ProposalContents;
  /** As typed, by line id. */
  quantities: Readonly<Record<number, string>>;
  removed: ReadonlySet<number>;
  problems: Readonly<Record<number, QuantityProblem>>;
  /** Nothing to save, or nothing left of the order. */
  refusal: "none" | "last" | null;
}

export interface EditSummary {
  changed: number;
  removed: number;
  /** Null while a quantity cannot be read. */
  total: string | null;
}

export interface Edit {
  /** Null while nobody edits. */
  draft: EditDraft | null;
  summary: EditSummary;
  /** Something was typed or removed that would be lost. */
  dirty: boolean;
  busy: boolean;
  failure: FailureState;
  start: () => void;
  stop: () => void;
  type: (line: number, text: string) => void;
  /** Take a quantity that the supplier accepts. */
  use: (line: number, quantity: string) => void;
  toggle: (line: number) => void;
  save: () => void;
  showCurrent: () => void;
}

const initialText = (line: ProposalLine): string => plainDecimal(line.quantity);

function summarise(draft: EditDraft): EditSummary {
  const kept = draft.contents.lines.filter((line) => !draft.removed.has(line.id)).map((line) => ({ line, text: draft.quantities[line.id] ?? "" }));
  const readable = kept.filter(({ text }) => isQuantity(text));
  return {
    changed: readable.filter(({ line, text }) => !sameQuantity(text, line.quantity)).length,
    removed: draft.removed.size,
    total: readable.length === kept.length ? totalOf(kept.map(({ line, text }) => ({ quantity: text, unitCost: line.unit_cost }))) : null,
  };
}

const NOTHING: EditSummary = { changed: 0, removed: 0, total: null };

/** Change quantities and remove items of a proposal that waits. The server decides what is saved. */
export function useEdit(contents: ProposalContents, reload: () => void): Edit {
  const { t } = useTranslation();
  const toast = useToast();
  const failure = useFailure();
  const onScreen = useOnScreen();
  const [draft, setDraft] = useState<EditDraft | null>(null);
  const [busy, setBusy] = useState(false);
  /** A save got no answer, so it may be stored. Then "nothing was saved" would be a guess. */
  const [unsure, setUnsure] = useState(false);
  /** The id of what gets the focus once it is on the page. A new object each time. */
  const [focus, setFocus] = useState<{ id: string } | null>(null);
  const summary = useMemo(() => (draft === null ? NOTHING : summarise(draft)), [draft]);

  useEffect(() => {
    if (focus !== null) {
      document.getElementById(focus.id)?.focus();
    }
  }, [focus]);

  const change = (update: (current: EditDraft) => Partial<EditDraft>): void => {
    if (!busy) {
      setDraft((current) => (current === null ? null : { ...current, refusal: null, ...update(current) }));
    }
  };
  const type = (line: number, text: string): void => {
    change(({ quantities, problems }) => ({ quantities: { ...quantities, [line]: text }, problems: without(problems, line) }));
  };
  const refuse = (current: EditDraft, found: Pick<EditDraft, "problems" | "refusal">): void => {
    setDraft({ ...current, ...found });
    setFocus({ id: EDIT_PROBLEMS });
  };
  const restart = (): void => {
    setDraft(null);
    setFocus({ id: "main" });
    reload();
  };

  const send = async (current: EditDraft): Promise<void> => {
    const { proposal, lines } = current.contents;
    const changed = lines.flatMap(({ id, quantity }) => {
      const text = current.quantities[id] ?? "";
      return current.removed.has(id) || sameQuantity(text, quantity) ? [] : [{ line: id, quantity: text }];
    });
    setBusy(true);
    try {
      await editProposal(proposal.id, { content_hash: proposal.content_hash, lines: changed, remove: [...current.removed] });
      toast("proposal.edited_toast");
      restart();
    } catch (error) {
      if (!onScreen.current) {
        toast(isApiError(error) && error.status < 500 ? "toast.save_failed" : "err.network_error"); // without an answer it may be saved
        return;
      }
      const refused = refusedQuantities(error);
      if (refused !== null) {
        refuse(current, { problems: refused, refusal: null });
      } else if (!endsSession(error)) {
        setUnsure((before) => (isApiError(error) && error.status < 502 ? before : true));
        // When the session ended the sign-in dialog says so, and the form stays as it is.
        failure.set(error);
        setFocus({ id: EDIT_FAILURE });
        if (isApiError(error) && CLOSING_STATUS.has(error.status) && error.code !== "proposal_busy") {
          setDraft(null);
          if (error.code !== "proposal_changed") {
            reload(); // decided, expired or cancelled by now: show it. After a change the reader asks for it.
          }
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const error = failure.error?.code === "proposal_changed" && !unsure ? { ...failure.error, text: t("err.proposal_changed_edit") } : failure.error;

  return {
    draft,
    summary,
    dirty: draft !== null && (draft.removed.size > 0 || draft.contents.lines.some((line) => draft.quantities[line.id] !== initialText(line))),
    busy,
    failure: { ...failure, error },
    start: () => {
      const [first] = contents.lines;
      failure.clear();
      setUnsure(false);
      setDraft({ contents, quantities: Object.fromEntries(contents.lines.map((line) => [line.id, initialText(line)])), removed: new Set(), problems: {}, refusal: null });
      if (first !== undefined) {
        setFocus({ id: quantityId(first.id) });
      }
    },
    stop: () => {
      failure.clear();
      setDraft(null);
      setFocus({ id: EDIT_BUTTON });
    },
    type,
    use: (line, quantity) => {
      type(line, quantity);
      setFocus({ id: quantityId(line) });
    },
    toggle: (line) => {
      change(({ removed, problems }) => {
        const next = new Set(removed);
        if (!next.delete(line)) {
          next.add(line);
        }
        return { removed: next, problems: without(problems, line) };
      });
    },
    save: () => {
      if (draft === null || busy || failure.blocked) {
        return;
      }
      failure.clear();
      const kept = draft.contents.lines.filter((line) => !draft.removed.has(line.id));
      const problems = Object.fromEntries(
        kept.flatMap((line) => {
          const problem = quantityProblem(line, draft.quantities[line.id] ?? "");
          return problem === null ? [] : [[line.id, problem]];
        }),
      );
      const refusal = Object.keys(problems).length > 0 ? null : kept.length === 0 ? "last" : summary.changed + summary.removed === 0 ? "none" : null;
      if (Object.keys(problems).length > 0 || refusal !== null) {
        refuse(draft, { problems, refusal });
      } else {
        void send({ ...draft, problems: {}, refusal: null });
      }
    },
    showCurrent: () => {
      failure.clear();
      restart();
    },
  };
}

function without(problems: EditDraft["problems"], line: number): EditDraft["problems"] {
  return Object.fromEntries(Object.entries(problems).filter(([id]) => id !== String(line)));
}

/** `lines` of a 400 quantities_refused, in the language of the request. */
function refusedQuantities(error: unknown): EditDraft["problems"] | null {
  if (!isApiError(error) || error.code !== "quantities_refused" || !Array.isArray(error.body["lines"])) {
    return null;
  }
  const lines = error.body["lines"] as { line: number; message: string; nearest: string[] }[];
  return Object.fromEntries(lines.map(({ line, message, nearest }) => [line, { kind: "server", text: message, nearest: nearest.map(plainDecimal) }]));
}
