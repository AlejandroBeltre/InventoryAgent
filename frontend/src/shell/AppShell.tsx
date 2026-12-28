import type React from "react";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, NavLink, Outlet, useLocation } from "react-router";

import { useAuth } from "../auth/AuthContext";
import { canManageUsers, PROPOSALS_NAV, TEAM_NAV, visibleNav, type NavItem } from "../auth/roles";
import { Icon } from "../components/Icon";
import { LanguageSwitch } from "../components/LanguageSwitch";
import { BrandMark } from "../components/Logo";
import { ToastProvider } from "../components/Toast";
import { AccountMenu } from "./AccountMenu";
import { OfflineBanner } from "./Connectivity";
import { useFocusMainOnNavigate } from "./useFocusMain";

/** Authenticated layout: skip link, top bar, role-aware nav, main (flows.md "Global rules"). */
export function AppShell(): React.JSX.Element {
  const { t } = useTranslation();
  const { state } = useAuth();
  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  const [navOpen, setNavOpen] = useState(false);
  const items = visibleNav(state.user?.role ?? null);

  useFocusMainOnNavigate(mainRef, location.pathname);

  const navLink = (item: NavItem): React.JSX.Element => (
    <NavLink
      key={item.id}
      to={item.path}
      onClick={() => {
        setNavOpen(false);
      }}
    >
      <Icon name={item.icon} />
      {t(item.labelKey)}
    </NavLink>
  );

  const label = navOpen ? t("a11y.menu_close") : t("a11y.menu_open");
  return (
    <div className="shell">
      <a className="skip" href="#main">
        {t("a11y.skip_to_content")}
      </a>
      <header className="topbar">
        <button
          type="button"
          className="btn menubtn"
          aria-expanded={navOpen}
          aria-controls="sidebar"
          aria-label={label}
          title={label}
          onClick={() => {
            setNavOpen((current) => !current);
          }}
        >
          <Icon name="menu" />
        </button>
        <Link className="brand" to="/">
          <BrandMark />
        </Link>
        <span className="tenant">
          <span className="sr-only">{t("shell.organisation")}: </span>
          {state.user?.tenant?.name ?? ""}
        </span>
        <span className="spacer" />
        <LanguageSwitch />
        <AccountMenu />
      </header>
      <nav className={navOpen ? "sidebar open" : "sidebar"} id="sidebar" aria-label={t("a11y.main_nav")}>
        {items.length === 0 ? null : (
          <>
            <h2>{t("nav.group_orders")}</h2>
            {navLink(PROPOSALS_NAV)}
          </>
        )}
        <h2 className="navgroup">{t("nav.group_data")}</h2>
        {items.map(navLink)}
        {canManageUsers(state.user?.role ?? null) ? (
          <>
            <h2 className="navgroup">{t("nav.group_admin")}</h2>
            {navLink(TEAM_NAV)}
          </>
        ) : null}
      </nav>
      <main id="main" tabIndex={-1} ref={mainRef}>
        <OfflineBanner />
        <ToastProvider>
          <Outlet />
        </ToastProvider>
      </main>
    </div>
  );
}
