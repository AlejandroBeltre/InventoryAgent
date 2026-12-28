// Endpoint functions for forecast runs and what each item got (S3-07, S4-09, S4-10). Thin and typed; no state.

import { apiDownload, apiRequest } from "./client";
import { withQuery, type QueryOf } from "./query";
import type { paths } from "./schema";
import type { ForecastDetail, ForecastRun, Page, TierReport } from "./types";

const RUNS = "/api/forecast-runs/" satisfies keyof paths;
const FORECASTS = "/api/forecasts/" satisfies keyof paths;

/** The newest run, or null when there is none. With `completed`, the newest whose forecasts are shown. */
export async function newestRun(query: Pick<QueryOf<typeof RUNS>, "completed">, signal?: AbortSignal): Promise<ForecastRun | null> {
  const page = await apiRequest<Page<ForecastRun>>(withQuery(RUNS, { ...query, page_size: 1 }), { signal });
  return page.results[0] ?? null;
}

export function startRun(): Promise<ForecastRun> {
  return apiRequest(RUNS, { method: "POST" });
}

export function getTierReport(runId: number, signal?: AbortSignal): Promise<TierReport> {
  return apiRequest(`${RUNS}${String(runId)}/tier-report/`, { signal });
}

export function downloadTierReport(runId: number): Promise<Blob> {
  return apiDownload(`${RUNS}${String(runId)}/tier-report/csv/`);
}

export function getForecast(id: number, signal?: AbortSignal): Promise<ForecastDetail> {
  return apiRequest(`${FORECASTS}${String(id)}/`, { signal });
}
