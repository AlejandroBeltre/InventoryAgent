import type React from "react";

/** Material Symbols Outlined glyph names used by the app (components.md icon table). */
export type IconName =
  | "visibility"
  | "visibility_off"
  | "language"
  | "account_circle"
  | "expand_more"
  | "expand_less"
  | "fact_check"
  | "password"
  | "logout"
  | "menu"
  | "inventory_2"
  | "local_shipping"
  | "point_of_sale"
  | "shopping_cart"
  | "category"
  | "warehouse"
  | "upload_file"
  | "error"
  | "warning"
  | "check_circle"
  | "info"
  | "arrow_back"
  | "add"
  | "edit"
  | "block"
  | "circle"
  | "search"
  | "filter_alt_off"
  | "swap_vert"
  | "arrow_upward"
  | "arrow_downward"
  | "chevron_left"
  | "chevron_right"
  | "autorenew"
  | "content_copy"
  | "download"
  | "phonelink_setup"
  | "print"
  | "admin_panel_settings"
  | "link"
  | "lock_reset"
  | "shield_lock"
  | "play_arrow"
  | "show_chart"
  | "close"
  | "undo";

/** Decorative glyph. The accessible name always comes from visible text or an aria-label. */
export function Icon({ name, className }: { name: IconName; className?: string }): React.JSX.Element {
  return (
    <span className={className === undefined ? "mi" : `mi ${className}`} aria-hidden="true">
      {name}
    </span>
  );
}
