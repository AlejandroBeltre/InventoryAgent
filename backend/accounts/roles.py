"""Roles, actions and the role-vs-action matrix (FR-A2, FR-F4).

This module is the single source of truth for what each role may do. It has no
Django imports so the matrix can be read, and tested, on its own. The matrix only
decides *whether a role is allowed an action*; the approve endpoint (a later task)
adds its own structural rules (different user, fresh MFA, hash binding).
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    BUYER = "buyer"
    APPROVER = "approver"
    VIEWER = "viewer"


class Action(StrEnum):
    VIEW = "view"  # read any tenant data
    EDIT_DATA = "edit_data"  # items, suppliers, imports, adjustments
    CREATE_PO = "create_po"  # create and edit draft / proposed POs
    APPROVE_PO = "approve_po"  # approve a non-risky PO
    APPROVE_RISKY_PO = "approve_risky_po"  # needs the elevated permission as well
    # Owner decision 2026-12-28: buyers and admins cancel an approved or ordered PO. An action of
    # its own, so that it can change without changing who creates POs.
    CANCEL_PO = "cancel_po"
    PLACE_PO = "place_po"  # mark an approved PO as ordered (FR-F7)
    MANAGE_USERS = "manage_users"  # memberships, roles, MFA policy
    # Owner decision 2026-12-20: granting or revoking the elevated approver flag is its
    # own admin-only action, so holding MANAGE_USERS alone cannot hand out risky approval.
    MANAGE_APPROVAL_FLAGS = "manage_approval_flags"
    MANAGE_SETTINGS = "manage_settings"  # tenant and policy configuration
    VIEW_AUDIT_LOG = "view_audit_log"  # read and export the whole audit log (FR-A5, FR-G4)


ROLE_ACTIONS: dict[Role, frozenset[Action]] = {
    Role.VIEWER: frozenset({Action.VIEW}),
    Role.BUYER: frozenset(
        {
            Action.VIEW,
            Action.EDIT_DATA,
            Action.CREATE_PO,
            Action.CANCEL_PO,
            Action.PLACE_PO,
        }
    ),
    Role.APPROVER: frozenset({Action.VIEW, Action.APPROVE_PO}),
    Role.ADMIN: frozenset(
        {
            Action.VIEW,
            Action.EDIT_DATA,
            Action.CREATE_PO,
            Action.CANCEL_PO,
            Action.PLACE_PO,
            Action.MANAGE_USERS,
            Action.MANAGE_APPROVAL_FLAGS,
            Action.MANAGE_SETTINGS,
            Action.VIEW_AUDIT_LOG,
        }
    ),
}

# Actions that additionally need Membership.can_approve_risky. Only the approver
# role may hold that flag (enforced by a database constraint on Membership).
ELEVATED_ACTIONS: frozenset[Action] = frozenset({Action.APPROVE_RISKY_PO})


def role_allows(role: Role, action: Action, *, elevated: bool = False) -> bool:
    """True if `role` (with or without the elevated flag) may perform `action`."""
    if action in ELEVATED_ACTIONS:
        return elevated and role is Role.APPROVER
    return action in ROLE_ACTIONS[role]
