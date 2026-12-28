import type { ProposalContents } from "../api/proposals";
import type { RiskCheck } from "../api/types";

// What the risk checks of a proposal say, in the order a reader needs it. The API decides how
// risky the order is (risk_severity); nothing here does.

export type Severity = "high" | "failed" | "medium" | "unchecked";
export type RiskKind = RiskCheck["kind"];

const WORST_FIRST: readonly Severity[] = ["high", "failed", "medium", "unchecked"];

export const CHECK_NAMES = {
  UNIT_PRICE: "proposal.check.price",
  QUANTITY: "proposal.check.quantity",
  DUPLICATE: "proposal.check.duplicate",
  NEW_SUPPLIER: "proposal.check.new_supplier",
  SPLIT_ORDER: "proposal.check.split",
  BUDGET_CAP: "proposal.check.budget",
} as const satisfies Record<RiskKind, string>;

const KINDS = Object.keys(CHECK_NAMES) as RiskKind[];
const LINE_KINDS: ReadonlySet<RiskKind> = new Set<RiskKind>(["UNIT_PRICE", "QUANTITY", "DUPLICATE"]);

export interface Flag {
  key: string;
  severity: Severity;
  kind: RiskKind;
  /** The line it is about; null for the whole order. */
  line: number | null;
  itemName: string | null;
  /** The reason from the API. Null for a check that was never made. */
  message: string | null;
}

/** Null when the check found no problem. */
function severityOf(check: RiskCheck): Severity | null {
  switch (check.status) {
    case "PASSED":
      return null;
    case "INSUFFICIENT_DATA":
      return "unchecked";
    case "FAILED":
      return "failed";
    case "FLAGGED":
      return check.severity === "HIGH" ? "high" : "medium";
  }
}

export interface RiskSummary {
  /** Worst first. A check that is missing is one of them: it is never taken as passed (NFR-1). */
  flags: Flag[];
  /** The checks that were made everywhere and found no problem. */
  clear: RiskKind[];
}

export function summarise({ lines, checks }: Pick<ProposalContents, "lines" | "checks">): RiskSummary {
  const flags: Flag[] = [];
  for (const check of checks) {
    const severity = severityOf(check);
    if (severity !== null) {
      flags.push({ key: String(check.id), severity, kind: check.kind, line: check.line, itemName: check.item_name, message: check.message });
    }
  }
  for (const kind of KINDS) {
    const made = new Set(checks.filter((check) => check.kind === kind).map((check) => check.line));
    const wanted = LINE_KINDS.has(kind) ? lines.map((line) => ({ line: line.id, itemName: line.item_name })) : [{ line: null, itemName: null }];
    for (const { line, itemName } of wanted) {
      if (!made.has(line)) {
        flags.push({ key: `${kind}-${String(line)}`, severity: "unchecked", kind, line, itemName, message: null });
      }
    }
  }
  flags.sort((a, b) => WORST_FIRST.indexOf(a.severity) - WORST_FIRST.indexOf(b.severity));
  return { flags, clear: KINDS.filter((kind) => !flags.some((flag) => flag.kind === kind)) };
}
