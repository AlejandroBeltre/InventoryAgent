import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useOnline } from "../api/connectivity";
import { Banner } from "../components/Banner";

/** Offline banner (role status) and a short "connection restored" notice (state.offline, state.back_online). */
export function OfflineBanner(): React.JSX.Element | null {
  const { t } = useTranslation();
  const online = useOnline();
  const wasOffline = useRef(false);
  const [restored, setRestored] = useState(false);

  useEffect(() => {
    if (!online) {
      wasOffline.current = true;
      return undefined;
    }
    if (wasOffline.current) {
      wasOffline.current = false;
      const show = window.setTimeout(() => {
        setRestored(true);
      }, 0);
      const hide = window.setTimeout(() => {
        setRestored(false);
      }, 4000);
      return () => {
        window.clearTimeout(show);
        window.clearTimeout(hide);
      };
    }
    return undefined;
  }, [online]);

  if (!online) {
    return (
      <Banner kind="warning" role="status" className="app-offline">
        <p>{t("state.offline")}</p>
      </Banner>
    );
  }
  if (restored) {
    return (
      <Banner kind="success" role="status" className="app-offline">
        <p>{t("state.back_online")}</p>
      </Banner>
    );
  }
  return null;
}
