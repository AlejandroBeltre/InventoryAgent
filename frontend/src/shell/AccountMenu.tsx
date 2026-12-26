import type React from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";

import { useAuth } from "../auth/AuthContext";
import { Icon } from "../components/Icon";

/** Account menu (components.md): Enter/Space/Down open and focus the first item, arrows cycle, Esc closes and returns focus, Tab closes. */
export function AccountMenu(): React.JSX.Element {
  const { t } = useTranslation();
  const { state, logout } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const role = state.user?.role ?? null;

  const items = (): HTMLElement[] => Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);

  useEffect(() => {
    if (open) {
      items()[0]?.focus();
    }
  }, [open]);

  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const onPointer = (event: MouseEvent): void => {
      if (wrapRef.current !== null && event.target instanceof Node && !wrapRef.current.contains(event.target)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointer);
    return () => {
      document.removeEventListener("mousedown", onPointer);
    };
  }, [open]);

  const close = (refocus: boolean): void => {
    setOpen(false);
    if (refocus) {
      buttonRef.current?.focus();
    }
  };

  const onMenuKeyDown = (event: React.KeyboardEvent): void => {
    const list = items();
    const index = list.indexOf(document.activeElement as HTMLElement);
    if (event.key === "Escape") {
      event.preventDefault();
      close(true);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      list[(index + 1) % list.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      list[(index - 1 + list.length) % list.length]?.focus();
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  };

  return (
    <div className="menuwrap" ref={wrapRef}>
      <button
        ref={buttonRef}
        type="button"
        className="btn"
        id="usermenu"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls="umenu"
        title={t("user.menu")}
        onClick={() => {
          setOpen((current) => !current);
        }}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        <Icon name="account_circle" />
        <span className="menulbl">{t("user.menu")}</span>
        <Icon name="expand_more" />
      </button>
      <div className="menu" id="umenu" role="menu" aria-labelledby="usermenu" hidden={!open} ref={menuRef} onKeyDown={onMenuKeyDown}>
        <div className="who" role="presentation">
          {t("user.signed_in_as", { email: state.user?.email ?? "" })}
          {role === null ? null : (
            <>
              <br />
              {t(`role.${role}`)}
            </>
          )}
        </div>
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            close(false);
            void navigate("/account/security");
          }}
        >
          <Icon name="shield_lock" />
          {t("security.title")}
        </button>
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            close(false);
            void navigate("/change-password");
          }}
        >
          <Icon name="password" />
          {t("user.change_password")}
        </button>
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            close(false);
            void logout().then(() => navigate("/login", { replace: true }));
          }}
        >
          <Icon name="logout" />
          {t("user.logout")}
        </button>
      </div>
    </div>
  );
}
