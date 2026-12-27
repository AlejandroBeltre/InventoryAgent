import type React from "react";

import { useOnline } from "../api/connectivity";
import { Icon } from "../components/Icon";
import type { Download } from "./useDownload";

interface DownloadButtonProps {
  download: Download;
  label: string;
  get: () => Promise<Blob>;
  fileName: string;
}

export function DownloadButton({ download, label, get, fileName }: DownloadButtonProps): React.JSX.Element {
  const online = useOnline();
  const off = !online || download.busy || download.failure.blocked;
  return (
    <button
      type="button"
      className="btn"
      aria-disabled={off ? true : undefined}
      onClick={() => {
        if (!off) {
          void download.save(get, fileName);
        }
      }}
    >
      <Icon name="download" />
      {label}
    </button>
  );
}
