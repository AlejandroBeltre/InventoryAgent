"""Membership management: the ONLY supported way to create or change memberships.

Every public function here runs inside one transaction and enforces, in this order:
the current tenant context exists, the acting user is an active admin of that
tenant (read from the database, never taken from arguments), then the specific
guards. Each guard raises its own error from accounts.exceptions. Every change
calls `_audit` inside the same transaction, so a change cannot be committed
without its audit record.

PHASE 1 STATE (S1-12): `_audit` raises NotImplementedError until it is wired to
the audit app (task S1-10, `record_event`). That is deliberate: no membership
write can succeed without an audit record, so nothing may call these functions in
production before phase 2 replaces `_audit`. Tests replace it with a recorder.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import IntegrityError, transaction
from tenants.context import get_current_tenant
from tenants.models import Tenant

from ._write_guard import service_writes
from .exceptions import (
    ActorNotAdminError,
    ElevatedFlagRoleError,
    InvalidRoleError,
    LastAdminError,
    MembershipNotFoundError,
    NoChangeError,
    SelfChangeError,
    UserAlreadyMemberError,
)
from .models import Membership, User
from .roles import Action, Role, role_allows


@dataclass(frozen=True)
class MembershipChange:
    """What `_audit` receives for one change (before is None on creation)."""

    event: str
    tenant_id: int
    actor_user_id: int | None
    target_membership_id: int
    target_user_id: int
    before: dict[str, Any] | None
    after: dict[str, Any]


def _audit(change: MembershipChange) -> None:
    """Record the change in the audit log. NOT WIRED YET (phase 2 of S1-12).

    Fails loudly on purpose (rule 3): it must not be a silent no-op.
    """
    raise NotImplementedError(
        "Membership audit wiring (S1-10 record_event) is not implemented yet; "
        "membership changes are refused until it is."
    )


def _snapshot(m: Membership) -> dict[str, Any]:
    return {"role": m.role, "is_active": m.is_active, "can_approve_risky": m.can_approve_risky}


def _require_admin_actor(actor: User) -> Membership:
    """The actor's active admin membership in the CURRENT tenant, or raise."""
    tenant = get_current_tenant()  # TenantContextMissing without a context
    if not isinstance(actor, User) or actor.pk is None or not actor.is_active:
        raise ActorNotAdminError("The acting user is not an active user")
    if not tenant.is_active:
        raise ActorNotAdminError("The current tenant is not active")
    mine = Membership.objects.filter(user_id=actor.pk, is_active=True).first()
    if mine is None or not role_allows(Role(mine.role), Action.MANAGE_USERS):
        raise ActorNotAdminError("The acting user is not an admin of the current tenant")
    return mine


def _parse_role(role: str) -> Role:
    try:
        return Role(role)
    except ValueError as exc:
        raise InvalidRoleError(f"Unknown role {role!r}") from exc


def _check_flag_role(role: Role, can_approve_risky: bool) -> None:
    if can_approve_risky and role is not Role.APPROVER:
        raise ElevatedFlagRoleError("can_approve_risky is only allowed on the approver role")


def _locked_target(membership_id: int) -> Membership:
    """The membership row, locked, from the current tenant only (foreign == missing)."""
    target = Membership.objects.select_for_update().filter(pk=membership_id).first()
    if target is None:
        raise MembershipNotFoundError("No such membership in the current tenant")
    return target


def _guard_last_admin(target: Membership) -> None:
    """Refuse when `target` is the only active admin. Locks all active admin rows."""
    admins = list(
        Membership.objects.select_for_update().filter(role=Role.ADMIN.value, is_active=True)
    )
    if len(admins) <= 1 and any(a.pk == target.pk for a in admins):
        raise LastAdminError("The tenant would be left without an active admin")


def _no_self(actor: User, target: Membership) -> None:
    if target.user_id == actor.pk:
        raise SelfChangeError("A user cannot change their own role, flags or activation")


def _commit_change(
    event: str, actor: User | None, target: Membership, before: dict[str, Any] | None
) -> Membership:
    with service_writes():
        target.save()
    return _emit(event, actor, target, before)


def _emit(
    event: str, actor: User | None, target: Membership, before: dict[str, Any] | None
) -> Membership:
    _audit(
        MembershipChange(
            event=event,
            tenant_id=target.tenant_id,
            actor_user_id=actor.pk if actor is not None else None,
            target_membership_id=target.pk,
            target_user_id=target.user_id,
            before=before,
            after=_snapshot(target),
        )
    )
    return target


def _create(
    event: str,
    actor: User | None,
    user: User,
    role: str,
    can_approve_risky: bool,
) -> Membership:
    parsed = _parse_role(role)
    _check_flag_role(parsed, can_approve_risky)
    tenant: Tenant = get_current_tenant()
    if Membership.own_access.resolve_for(user) is not None:
        raise UserAlreadyMemberError("The user already has a membership")
    membership = Membership(
        user=user, tenant=tenant, role=parsed.value, can_approve_risky=can_approve_risky
    )
    try:
        with service_writes(), transaction.atomic():  # savepoint: keep the outer txn usable
            membership.save()
    except IntegrityError as exc:
        # Lost a race with another creation for the same user; the DB constraint won.
        raise UserAlreadyMemberError("The user already has a membership") from exc
    return _emit(event, actor, membership, None)


@transaction.atomic
def create_membership(
    *, actor: User, user: User, role: str, can_approve_risky: bool = False
) -> Membership:
    """Add `user` to the current tenant. The actor must be an admin of that tenant."""
    admin = _require_admin_actor(actor)
    if user.pk == admin.user_id:
        raise SelfChangeError("A user cannot change their own role, flags or activation")
    return _create("membership.created", actor, user, role, can_approve_risky)


@transaction.atomic
def bootstrap_membership(*, user: User, role: str, can_approve_risky: bool = False) -> Membership:
    """System path, no acting admin: provisioning a tenant's first admin, seeds, tests.

    It still needs a tenant context and still audits (actor is recorded as None).
    It is not an API for request handling; importing it outside accounts/ and
    tests is banned by the hardening tests.
    """
    return _create("membership.bootstrapped", None, user, role, can_approve_risky)


@transaction.atomic
def change_role(*, actor: User, membership_id: int, role: str) -> Membership:
    _require_admin_actor(actor)
    parsed = _parse_role(role)
    target = _locked_target(membership_id)
    _no_self(actor, target)
    if target.role == parsed.value:
        raise NoChangeError("The membership already has this role")
    _check_flag_role(parsed, target.can_approve_risky)
    if target.role == Role.ADMIN.value and target.is_active:
        _guard_last_admin(target)
    before = _snapshot(target)
    target.role = parsed.value
    return _commit_change("membership.role_changed", actor, target, before)


@transaction.atomic
def set_can_approve_risky(*, actor: User, membership_id: int, value: bool) -> Membership:
    _require_admin_actor(actor)
    target = _locked_target(membership_id)
    _no_self(actor, target)
    if target.can_approve_risky == value:
        raise NoChangeError("The flag already has this value")
    _check_flag_role(Role(target.role), value)
    before = _snapshot(target)
    target.can_approve_risky = value
    return _commit_change("membership.risky_flag_changed", actor, target, before)


@transaction.atomic
def deactivate_membership(*, actor: User, membership_id: int) -> Membership:
    _require_admin_actor(actor)
    target = _locked_target(membership_id)
    _no_self(actor, target)
    if not target.is_active:
        raise NoChangeError("The membership is already inactive")
    if target.role == Role.ADMIN.value:
        _guard_last_admin(target)
    before = _snapshot(target)
    target.is_active = False
    return _commit_change("membership.deactivated", actor, target, before)


@transaction.atomic
def reactivate_membership(*, actor: User, membership_id: int) -> Membership:
    _require_admin_actor(actor)
    target = _locked_target(membership_id)
    _no_self(actor, target)
    if target.is_active:
        raise NoChangeError("The membership is already active")
    before = _snapshot(target)
    target.is_active = True
    return _commit_change("membership.reactivated", actor, target, before)
