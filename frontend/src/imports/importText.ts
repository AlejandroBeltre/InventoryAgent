// Import codes to the design's copy: import.row.*, import.err.* and import.status.*. A code without
// copy shows the server's own message, never nothing (docs/design/copy/README.md).

import type { TFunction } from "i18next";

import { isApiError, isNetworkError } from "../api/errors";
import type { ImportEntity, ImportJob, ImportOptions, ImportRowError, ImportStatus } from "../api/types";
import { describeError, type ErrorText } from "../i18n/errorText";
import { formatFileSize, formatNumber } from "../i18n/format";
import type { resources } from "../i18n/index";
import type { Language } from "../i18n/language";

type CopyKey = keyof typeof resources.en.translation;

export const ENTITIES: readonly ImportEntity[] = ["items", "suppliers", "supplier_parts", "sales", "purchases", "stock"];

/** Where the imported records are. */
export const ENTITY_PATHS: Readonly<Record<ImportEntity, string>> = {
  items: "/items",
  suppliers: "/suppliers",
  supplier_parts: "/supplier-parts",
  sales: "/sales",
  purchases: "/purchases",
  stock: "/stock?tab=counts",
};

export const STATUS_KEYS = {
  check_queued: "import.status.queued",
  checking: "import.status.checking",
  ready: "import.status.ready",
  queued: "import.status.queued",
  running: "import.status.running",
  succeeded: "import.status.succeeded",
  completed_with_rejections: "import.status.completed_with_rejections",
  failed: "import.status.failed",
  cancelled: "import.status.cancelled",
  expired: "import.status.expired",
} as const satisfies Record<ImportStatus, CopyKey>;

const ROW_KEYS: Readonly<Record<string, CopyKey | undefined>> = {
  required: "import.row.required",
  not_integer: "import.row.not_integer",
  decimal_format: "import.row.decimal_format",
  max_decimals: "import.row.max_decimals",
  positive_number: "import.row.positive_number",
  max_quantity: "import.row.max_quantity",
  negative: "import.row.negative",
  invalid_date: "import.row.invalid_date",
  received_before_ordered: "import.row.received_before_ordered",
  unknown_item: "import.row.unknown_item",
  unknown_supplier: "import.row.unknown_supplier",
  duplicate_in_file: "import.row.duplicate_in_file",
  already_exists: "import.row.already_exists",
  too_long: "import.row.too_long",
  net_content_both: "import.row.net_content_both",
  // invalid_unit and invalid_choice: the server's message also lists the allowed values.
};

export function rowReason(t: TFunction, error: ImportRowError): string {
  const key = ROW_KEYS[error.code];
  return key === undefined ? error.message : t(key, error.params as Record<string, string | number>);
}

/** Problems of a file that the browser or the API finds before there is a job. */
function fileProblem(t: TFunction, language: Language, code: string, limits: ImportOptions): string | null {
  switch (code) {
    case "file_too_large":
      return t("import.err.file_too_large", { maxSize: formatFileSize(limits.max_file_bytes, language) });
    case "wrong_type":
      return t("import.err.wrong_type");
    case "empty_file":
      return t("import.err.empty_file");
    case "upload_failed":
      return t("import.err.upload_failed");
    default:
      return null;
  }
}

export function uploadError(t: TFunction, language: Language, error: unknown, limits: ImportOptions): ErrorText {
  if (isNetworkError(error)) {
    return { text: t("import.err.upload_failed"), code: "upload_failed", requestId: null, localised: true };
  }
  if (isApiError(error)) {
    const code = error.status === 413 ? "file_too_large" : error.code; // a gateway's 413 has no code
    const text = fileProblem(t, language, code, limits);
    if (text !== null) {
      return { text, code, requestId: error.requestId, localised: true };
    }
  }
  return requestError(t, error);
}

/** A failed commit, cancel or upload. queue_unavailable is a 503 whose message says that nothing was imported. */
export function requestError(t: TFunction, error: unknown): ErrorText {
  const described = describeError(t, error);
  return isApiError(error) && error.code === "queue_unavailable" ? { ...described, text: error.detail, localised: false } : described;
}

/** Why a job failed. */
export function jobError(t: TFunction, language: Language, job: ImportJob): ErrorText | null {
  if (job.error === null) {
    return null;
  }
  const { code, message, params, reference } = job.error;
  const max = params["max"];
  let text = message; // missing_columns: the server names the columns as the template does
  if (code === "too_many_rows" && typeof max === "number") {
    text = t("import.err.too_many_rows", { maxRows: formatNumber(max, language) });
  } else if (code === "unreadable") {
    text = t("import.err.unreadable");
  } else if (code === "empty_file") {
    text = t("import.err.empty_file");
  }
  return { text, code, requestId: reference === "" ? null : reference, localised: text !== message };
}
