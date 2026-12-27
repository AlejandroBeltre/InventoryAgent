import { useState } from "react";

import { useFailure, type FailureState } from "../components/useFailure";

export interface Download {
  busy: boolean;
  failure: FailureState;
  /** Get a file with the session's token and hand it to the browser to save under `name`. */
  save: (get: () => Promise<Blob>, name: string) => Promise<void>;
}

export function useDownload(): Download {
  const failure = useFailure();
  const [busy, setBusy] = useState(false);
  const save = async (get: () => Promise<Blob>, name: string): Promise<void> => {
    if (busy || failure.blocked) {
      return;
    }
    failure.clear();
    setBusy(true);
    try {
      const url = URL.createObjectURL(await get());
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      document.body.append(link);
      link.click();
      link.remove();
      // Some browsers read the file only after the click has returned.
      setTimeout(() => {
        URL.revokeObjectURL(url);
      }, 60_000);
    } catch (problem) {
      failure.set(problem);
    } finally {
      setBusy(false);
    }
  };
  return { busy, failure, save };
}
