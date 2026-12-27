import type React from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { Icon } from "../components/Icon";

/** The other way to fill an empty list. */
export function ImportLink(): React.JSX.Element {
  const { t } = useTranslation();
  return (
    <Link className="btn" to="/import">
      <Icon name="upload_file" />
      {t("nav.import")}
    </Link>
  );
}
