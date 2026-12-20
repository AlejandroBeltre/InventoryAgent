"""Typed errors for membership management. Each guard raises its own class.

None of these is ever caught and ignored inside accounts/. Callers (views, jobs)
map them to responses; a guard failure must stay visible.
"""

from __future__ import annotations


class MembershipError(Exception):
    """Base class for membership guard failures."""


class MembershipWriteForbidden(MembershipError):
    """A write reached the Membership model or queryset outside accounts.services."""


class MembershipImmutableError(MembershipError):
    """tenant and user of a membership never change after creation."""


class ActorNotAdminError(MembershipError):
    """The acting user is not an active admin of the current tenant."""


class SelfChangeError(MembershipError):
    """A user may not change their own role, flags or activation."""


class LastAdminError(MembershipError):
    """The change would leave the tenant without an active admin."""


class ElevatedFlagRoleError(MembershipError):
    """can_approve_risky may only be set on the approver role."""


class InvalidRoleError(MembershipError):
    """The role is not one of the known roles."""


class MembershipNotFoundError(MembershipError):
    """No such membership in the current tenant (foreign and missing look the same)."""


class UserAlreadyMemberError(MembershipError):
    """The user already has a membership (MVP: one tenant per user)."""


class NoChangeError(MembershipError):
    """The requested change equals the current state; nothing was written."""


class UserHasMembershipError(MembershipError):
    """A user with a membership cannot be deleted; remove the membership first."""


class BootstrapNotAllowedError(MembershipError):
    """bootstrap_membership only creates the first admin of a tenant without an active admin."""


class MembershipConflictError(MembershipError):
    """Deadlock or serialization failure while changing memberships; retry the call."""
