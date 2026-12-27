// Endpoint functions for the CSV and Excel import (S2-05). Thin and typed; no state.

import { apiDownload, apiRequest } from "./client";
import { withQuery, type QueryOf } from "./query";
import type { paths } from "./schema";
import type { ImportEntity, ImportJob, ImportJobDetail, ImportOptions, ImportRowError, Page } from "./types";

export type ImportQuery = QueryOf<"/api/imports/">;
export type ImportErrorQuery = QueryOf<"/api/import-errors/">;
export type ImportErrorOrdering = NonNullable<ImportErrorQuery["ordering"]>[number];
export type TemplateQuery = Required<QueryOf<"/api/imports/templates/{entity}/">>;

const IMPORTS = "/api/imports/" satisfies keyof paths;
const OPTIONS = "/api/imports/options/" satisfies keyof paths;
const TEMPLATES = "/api/imports/templates/{entity}/" satisfies keyof paths;
const ROW_ERRORS = "/api/import-errors/" satisfies keyof paths;

/** The upload limits, and the columns of each template in the UI language. */
export function getImportOptions(signal?: AbortSignal): Promise<ImportOptions> {
  return apiRequest(OPTIONS, { signal });
}

export function downloadTemplate(entity: ImportEntity, query: TemplateQuery): Promise<Blob> {
  return apiDownload(withQuery(TEMPLATES.replace("{entity}", entity), query));
}

export function listImports(query: ImportQuery, signal?: AbortSignal): Promise<Page<ImportJob>> {
  return apiRequest(withQuery(IMPORTS, query), { signal });
}

export function getImport(id: number, signal?: AbortSignal): Promise<ImportJobDetail> {
  return apiRequest(`${IMPORTS}${id}/`, { signal });
}

/** Upload a file and start its check. Nothing is imported until commitImport. */
export function uploadImport(entity: ImportEntity, file: File, onProgress: (fraction: number) => void, signal: AbortSignal): Promise<ImportJobDetail> {
  return apiRequest(withQuery(IMPORTS, { entity }), {
    method: "POST",
    upload: { file, headers: { "X-File-Name": encodeURIComponent(file.name) }, onProgress },
    signal,
  });
}

export function commitImport(id: number): Promise<ImportJobDetail> {
  return apiRequest(`${IMPORTS}${id}/commit/`, { method: "POST" });
}

export function cancelImport(id: number): Promise<ImportJobDetail> {
  return apiRequest(`${IMPORTS}${id}/cancel/`, { method: "POST" });
}

export function listImportErrors(query: ImportErrorQuery, signal?: AbortSignal): Promise<Page<ImportRowError>> {
  return apiRequest(withQuery(ROW_ERRORS, query), { signal });
}

export function downloadErrorReport(id: number): Promise<Blob> {
  return apiDownload(`${IMPORTS}${id}/error-report/`);
}
