import type { IconName } from "../components/Icon";
import type { Role } from "../api/types";

// Navigation map (docs/design/flows.md "Nav by role"): Items, Suppliers, Sales, Supplier parts, Purchases and
// Stock for every role; Import only for admin and buyer (EDIT_DATA). Later sections are omitted
// (open question Q2). The UI only hides what a role can never do; the server enforces.

export type NavId = "items" | "suppliers" | "sales" | "supplier_parts" | "purchases" | "stock" | "import" | "team" | "proposals";

export interface NavItem {
  id: NavId;
  path: string;
  labelKey: "nav.items" | "nav.suppliers" | "nav.sales" | "nav.supplier_parts" | "nav.purchases" | "nav.stock" | "nav.import" | "nav.team" | "nav.proposals";
  icon: IconName;
  /** Needs the EDIT_DATA action (admin, buyer). */
  needsEdit: boolean;
}

export const NAV_ITEMS: readonly NavItem[] = [
  { id: "items", path: "/items", labelKey: "nav.items", icon: "inventory_2", needsEdit: false },
  { id: "suppliers", path: "/suppliers", labelKey: "nav.suppliers", icon: "local_shipping", needsEdit: false },
  { id: "sales", path: "/sales", labelKey: "nav.sales", icon: "point_of_sale", needsEdit: false },
  { id: "supplier_parts", path: "/supplier-parts", labelKey: "nav.supplier_parts", icon: "category", needsEdit: false },
  { id: "purchases", path: "/purchases", labelKey: "nav.purchases", icon: "shopping_cart", needsEdit: false },
  { id: "stock", path: "/stock", labelKey: "nav.stock", icon: "warehouse", needsEdit: false },
  { id: "import", path: "/import", labelKey: "nav.import", icon: "upload_file", needsEdit: true },
];

/** The Orders group (flows.md "S5-09 Proposals"): every role reads them. */
export const PROPOSALS_NAV: NavItem = { id: "proposals", path: "/proposals", labelKey: "nav.proposals", icon: "fact_check", needsEdit: false };

/** The Administration group (flows.md "Team verification"): administrators only. */
export const TEAM_NAV: NavItem = { id: "team", path: "/team", labelKey: "nav.team", icon: "admin_panel_settings", needsEdit: false };

const ROLES: readonly string[] = ["admin", "buyer", "approver", "viewer"];

export function isRole(value: unknown): value is Role {
  return typeof value === "string" && ROLES.includes(value);
}

export function canEditData(role: Role | null): boolean {
  return role === "admin" || role === "buyer";
}

/** MANAGE_USERS on the server. */
export function canManageUsers(role: Role | null): boolean {
  return role === "admin";
}

/** APPROVE_PO on the server, which also asks who created and edited the proposal. */
export function canApprove(role: Role | null): boolean {
  return role === "approver";
}

/** Fails closed: an unknown or missing role sees nothing. */
export function visibleNav(role: Role | null): NavItem[] {
  if (!isRole(role)) {
    return [];
  }
  return NAV_ITEMS.filter((item) => !item.needsEdit || canEditData(role));
}

export function navItemFor(id: NavId): NavItem {
  const found = NAV_ITEMS.find((item) => item.id === id);
  if (found === undefined) {
    throw new Error(`Unknown nav item: ${id}`);
  }
  return found;
}
