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

import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from tenants.context import get_current_tenant
from tenants.models import Tenant

from ._write_guard import service_writes
from .exceptions import (
    ActorNotAdminError,
    BootstrapNotAllowedError,
    ElevatedFlagRoleError,
    InvalidRoleError,
    LastAdminError,
    MembershipConflictError,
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


_RETRYABLE_SQLSTATES = {"40P01", "40001"}  # deadlock_detected, serialization_failure


def _service[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run `fn` in one transaction; map deadlock/serialization errors to a typed error."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            with transaction.atomic():
                return fn(*args, **kwargs)
        except OperationalError as exc:
            if getattr(exc.__cause__, "sqlstate", None) in _RETRYABLE_SQLSTATES:
                raise MembershipConflictError(
                    "Concurrent membership change; nothing was written, retry the call"
                ) from exc
            raise

    return wrapper


def _snapshot(m: Membership) -> dict[str, Any]:
    return {"role": m.role, "is_active": m.is_active, "can_approve_risky": m.can_approve_risky}


@dataclass(frozen=True)
class _Locked:
    actor: Membership
    target: Membership | None
    admins: list[Membership]

    def require_target(self) -> Membership:
        if self.target is None:
            raise MembershipNotFoundError("No target membership was requested")
        return self.target


def _lock(actor: User, membership_id: int | None = None) -> _Locked:
    """Re-read the actor, tenant and rows from the DB and lock them in ONE ordered pass.

    Nothing about the actor or tenant is taken from the in-memory objects: a stale
    `User` (deactivated in the database) cannot act. The actor row, the target row and
    every active admin row are locked together, ordered by pk, so two callers always
    take locks in the same order (no deadlock between two admins demoting each other).
    """
    tenant = get_current_tenant()  # TenantContextMissing without a context
    if not isinstance(actor, User) or actor.pk is None:
        raise ActorNotAdminError("The acting user is not a saved user")
    if not User.objects.filter(pk=actor.pk, is_active=True).exists():
        raise ActorNotAdminError("The acting user is not an active user")
    if not Tenant.objects.filter(pk=tenant.pk, is_active=True).exists():
        raise ActorNotAdminError("The current tenant is not active")
    wanted = Q(user_id=actor.pk) | Q(role=Role.ADMIN.value, is_active=True)
    if membership_id is not None:
        wanted |= Q(pk=membership_id)
    rows = list(Membership.objects.select_for_update().filter(wanted).order_by("pk"))
    mine = next((r for r in rows if r.user_id == actor.pk), None)
    if mine is None or not mine.is_active or not role_allows(Role(mine.role), Action.MANAGE_USERS):
        raise ActorNotAdminError("The acting user is not an admin of the current tenant")
    target = None
    if membership_id is not None:
        target = next((r for r in rows if r.pk == membership_id), None)
        if target is None:
            raise MembershipNotFoundError("No such membership in the current tenant")
    admins = [r for r in rows if r.role == Role.ADMIN.value and r.is_active]
    return _Locked(mine, target, admins)


def _parse_role(role: str) -> Role:
    try:
        return Role(role)
    except ValueError as exc:
        raise InvalidRoleError(f"Unknown role {role!r}") from exc


def _check_flag_role(role: Role, can_approve_risky: bool) -> None:
    if can_approve_risky and role is not Role.APPROVER:
        raise ElevatedFlagRoleError("can_approve_risky is only allowed on the approver role")


def _guard_last_admin(target: Membership, admins: list[Membership]) -> None:
    """Refuse when `target` is the only active admin (`admins` is the locked admin set)."""
    if len(admins) <= 1 and any(a.pk == target.pk for a in admins):
        raise LastAdminError("The tenant would be left without an active admin")


def _no_self(actor: User, target: Membership) -> None:
    if target.user_id == actor.pk:
        raise SelfChangeError("A user cannot change their own role, flags or activation")


def _emit(
    event: str,
    actor: User | None,
    target: Membership,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None = None,
) -> Membership:
    _audit(
        MembershipChange(
            event=event,
            tenant_id=target.tenant_id,
            actor_user_id=actor.pk if actor is not None else None,
            target_membership_id=target.pk,
            target_user_id=target.user_id,
            before=before,
            after=_snapshot(target) if after is None else after,
        )
    )
    return target


def _commit_change(
    event: str, actor: User | None, target: Membership, before: dict[str, Any] | None
) -> Membership:
    with service_writes():
        target.save()
    return _emit(event, actor, target, before)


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


@_service
def create_membership(
    *, actor: User, user: User, role: str, can_approve_risky: bool = False
) -> Membership:
    """Add `user` to the current tenant. The actor must be an admin of that tenant."""
    locked = _lock(actor)
    if user.pk == locked.actor.user_id:
        raise SelfChangeError("A user cannot change their own role, flags or activation")
    return _create("membership.created", actor, user, role, can_approve_risky)


@_service
def bootstrap_membership(*, user: User, role: str = "admin") -> Membership:
    """System path, no acting admin: the FIRST admin of a tenant that has none.

    Refused unless the current tenant has no active admin and `role` is admin, so it
    cannot add privileges to a tenant that is already administered. The tenant row is
    locked so two concurrent bootstraps cannot both pass. Not an API for request
    handling: importing it outside accounts/ and tests is banned by the hardening
    tests; a runtime entry point should be a management command.
    """
    tenant = get_current_tenant()
    Tenant.objects.select_for_update().get(pk=tenant.pk)
    if role != Role.ADMIN.value:
        raise BootstrapNotAllowedError("bootstrap_membership only creates an admin")
    if Membership.objects.filter(role=Role.ADMIN.value, is_active=True).exists():
        raise BootstrapNotAllowedError("The tenant already has an active admin")
    return _create("membership.bootstrapped", None, user, role, False)


@_service
def change_role(*, actor: User, membership_id: int, role: str) -> Membership:
    locked = _lock(actor, membership_id)
    target = locked.require_target()
    parsed = _parse_role(role)
    _no_self(actor, target)
    if target.role == parsed.value:
        raise NoChangeError("The membership already has this role")
    _check_flag_role(parsed, target.can_approve_risky)
    if target.role == Role.ADMIN.value and target.is_active:
        _guard_last_admin(target, locked.admins)
    before = _snapshot(target)
    target.role = parsed.value
    return _commit_change("membership.role_changed", actor, target, before)


@_service
def set_can_approve_risky(*, actor: User, membership_id: int, value: bool) -> Membership:
    target = _lock(actor, membership_id).require_target()
    _no_self(actor, target)
    if target.can_approve_risky == value:
        raise NoChangeError("The flag already has this value")
    _check_flag_role(Role(target.role), value)
    before = _snapshot(target)
    target.can_approve_risky = value
    return _commit_change("membership.risky_flag_changed", actor, target, before)


@_service
def deactivate_membership(*, actor: User, membership_id: int) -> Membership:
    locked = _lock(actor, membership_id)
    target = locked.require_target()
    _no_self(actor, target)
    if not target.is_active:
        raise NoChangeError("The membership is already inactive")
    if target.role == Role.ADMIN.value:
        _guard_last_admin(target, locked.admins)
    before = _snapshot(target)
    target.is_active = False
    return _commit_change("membership.deactivated", actor, target, before)


@_service
def reactivate_membership(*, actor: User, membership_id: int) -> Membership:
    target = _lock(actor, membership_id).require_target()
    _no_self(actor, target)
    if target.is_active:
        raise NoChangeError("The membership is already active")
    before = _snapshot(target)
    target.is_active = True
    return _commit_change("membership.reactivated", actor, target, before)


@_service
def remove_membership(*, actor: User, membership_id: int) -> None:
    """Delete a membership. The only supported way to remove one."""
    locked = _lock(actor, membership_id)
    target = locked.require_target()
    _no_self(actor, target)
    if target.role == Role.ADMIN.value and target.is_active:
        _guard_last_admin(target, locked.admins)
    before = _snapshot(target)
    snapshot = Membership(
        pk=target.pk, tenant_id=target.tenant_id, user_id=target.user_id, role=target.role
    )
    with service_writes():
        target.delete()
    _emit("membership.removed", actor, snapshot, before, after={})
