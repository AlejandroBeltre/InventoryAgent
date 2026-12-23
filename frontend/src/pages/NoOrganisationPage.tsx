import type React from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router";

import { useAuth } from "../auth/AuthContext";
import { Banner, ErrorCodeLine } from "../components/Banner";
import { usePageTitle } from "../components/usePageTitle";

/** `no_active_tenant`: only Change password and Log out; no nav, no data calls (flows.md). */
export function NoOrganisationPage(): React.JSX.Element {
  const { t } = useTranslation();
  const { state, logout } = useAuth();
  const navigate = useNavigate();
  usePageTitle("tenant.none_title");
  const reason = state.user?.denial_reason ?? null;
  return (
    <>
      <h1>{t("tenant.none_title")}</h1>
      <Banner kind="warning" role="status" title={reason === null ? undefined : t(`tenant.reason.${reason}`)}>
        <p>{t("tenant.none_body")}</p>
        <ErrorCodeLine code="no_active_tenant" />
      </Banner>
      <div className="actions">
        <Link className="btn" to="/change-password">
          {t("user.change_password")}
        </Link>
        <button
          type="button"
          className="btn"
          onClick={() => {
            void logout().then(() => navigate("/login", { replace: true }));
          }}
        >
          {t("user.logout")}
        </button>
      </div>
    </>
  );
}
