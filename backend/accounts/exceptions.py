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


class MissingActionError(ActorNotAdminError):
    """The acting admin lacks the specific action (e.g. MANAGE_APPROVAL_FLAGS)."""


class ActorNotMemberError(MembershipError):
    """The actor named in an audit event is not an active member of the current tenant."""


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


class MemberInactiveError(MembershipError):
    """The user or their membership is not active, so there is no access to protect."""


class NoChangeError(MembershipError):
    """The requested change equals the current state; nothing was written."""


class UserHasMembershipError(MembershipError):
    """A user with a membership cannot be deleted; remove the membership first."""


class BootstrapNotAllowedError(MembershipError):
    """bootstrap_membership only creates the first admin of a tenant without an active admin."""


class BootstrapRefused(MembershipError):
    """The bootstrap command refused; `code` says why (machine-readable), nothing was written.

    Codes: tenant_not_found, tenant_ambiguous, tenant_inactive, user_not_found,
    user_inactive, tenant_administered, user_already_member, conflict; from set_tenant_currency also
    currency_unknown, currency_already_set and no_change.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class BootstrapReadbackFailed(MembershipError):
    """The bootstrap committed (admin and audit event exist) but the read-back failed."""


class MembershipConflictError(MembershipError):
    """Deadlock or serialization failure while changing memberships.

    `retry_in_place` is False when the service ran inside the caller's outer
    transaction: the database has aborted that whole transaction, so the caller must
    roll it back and retry from the start. Services should be called outside an
    outer atomic block.
    """

    def __init__(self, message: str, *, retry_in_place: bool) -> None:
        super().__init__(message)
        self.retry_in_place = retry_in_place
