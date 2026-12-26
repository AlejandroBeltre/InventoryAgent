import type { ImportJob } from "../api/types";

const WORKING: readonly ImportJob["status"][] = ["check_queued", "checking", "queued", "running"];

/** A worker is on it, or about to be. */
export const isWorking = (job: ImportJob): boolean => WORKING.includes(job.status);

export type Step = 1 | 2 | 3 | 4;

/** The wizard step that shows a job: 2 while the file is checked or was refused, 3 to review, 4 from the commit on. */
export function stepOf(job: ImportJob): Step {
  switch (job.status) {
    case "check_queued":
    case "checking":
      return 2;
    case "ready":
      return 3;
    case "failed":
      return job.checked_at === null ? 2 : 4;
    default:
      return 4;
  }
}
