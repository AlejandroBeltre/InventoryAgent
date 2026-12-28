"""Membership management: the ONLY supported way to create or change memberships.

Every public function here runs inside one transaction and enforces, in this order:
the current tenant context exists, the acting user is an active admin of that
tenant (read from the database, never taken from arguments), then the specific
guards. Each guard raises its own error from accounts.exceptions.

Audit (rule 5): each successful change records exactly one event through
audit.services.record_event, inside the same transaction, with no try/except: if
the event cannot be written the membership change is rolled back. Refused calls
write nothing. Event types: membership.created, .bootstrapped, .role_changed,
.risky_flag_changed, .deactivated, .reactivated, .removed.

Call these functions OUTSIDE an outer transaction.atomic(): a deadlock aborts the
whole outer transaction, so MembershipConflictError(retry_in_place=False) then means
"roll back and start over", not "call again".
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from audit.models import AuditEvent
from audit.services import diff_snapshots, record_event
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import DatabaseError, IntegrityError, OperationalError, connection, transaction
from django.db.models import Q
from tenants.context import get_current_tenant, tenant_context
from tenants.models import Currency, RateCurrency, Tenant

from engine.calendar_covariates import supported_countries

from . import enrolment_links, locking, mfa, tokens
from ._write_guard import service_writes
from .exceptions import (
    ActorNotAdminError,
    ActorNotMemberError,
    BootstrapNotAllowedError,
    BootstrapReadbackFailed,
    BootstrapRefused,
    ElevatedFlagRoleError,
    InvalidRoleError,
    LastAdminError,
    MemberInactiveError,
    MembershipConflictError,
    MembershipNotFoundError,
    MissingActionError,
    NoChangeError,
    SelfChangeError,
    UserAlreadyMemberError,
)
from .models import Membership, User
from .roles import Action, Role, role_allows

_RETRYABLE_SQLSTATES = {"40P01", "40001"}  # deadlock_detected, serialization_failure


def _service[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run `fn` in one transaction; map deadlock/serialization errors to a typed error."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        in_outer = connection.in_atomic_block
        try:
            with transaction.atomic():
                return fn(*args, **kwargs)
        except OperationalError as exc:
            if getattr(exc.__cause__, "sqlstate", None) in _RETRYABLE_SQLSTATES:
                raise MembershipConflictError(
                    "Concurrent membership change; nothing was written. "
                    + (
                        "Retry the call."
                        if not in_outer
                        else "The outer transaction is aborted: roll it back and start over."
                    ),
                    retry_in_place=not in_outer,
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


def _lock(actor: User, membership_id: int | None = None, *extra: Action) -> _Locked:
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
    for action in extra:
        if not role_allows(Role(mine.role), action):
            raise MissingActionError(f"The acting user may not {action.value}")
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


def _record(
    event: str,
    actor: User | None,
    target: Membership,
    before: dict[str, Any] | None,
    after: dict[str, Any],
) -> None:
    """Write the audit event for a change. Same transaction, no try/except.

    The actor must be an active member of the current tenant (S1-10 review F10); the
    payload holds role, flag and activation values only, never credentials.
    """
    if (
        actor is not None
        and not Membership.objects.filter(user_id=actor.pk, is_active=True).exists()
    ):
        raise ActorNotMemberError("The audit actor is not an active member of the current tenant")
    record_event(
        event_type=event,
        actor=actor,
        target=target,
        payload={
            "target_user_id": target.user_id,
            "before": before,
            "after": after,
            "changes": diff_snapshots(before or {}, after),
        },
    )


def _emit(
    event: str,
    actor: User | None,
    target: Membership,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None = None,
) -> Membership:
    _record(event, actor, target, before, _snapshot(target) if after is None else after)
    return target


def _commit_change(
    event: str, actor: User | None, target: Membership, before: dict[str, Any] | None
) -> Membership:
    with service_writes():
        target.save()
    return _emit(event, actor, target, before)


def _apply_mfa_role(membership: Membership, actor: User | None) -> None:
    """When a member becomes an approver or administrator, remove an authenticator they set up
    without an administrator's link: whoever knew the password could have set it up (S2-26
    review F1). They enrol again with a link, issued as usual. Without a trusted authenticator their
    sessions end too, so none carries the new role without a second factor (re-review R1).

    The user row is locked even when there is nothing to remove, so an enrolment in flight either
    commits first and is seen here, or sees the new role and needs a link."""
    if membership.role not in mfa.MFA_ROLES:
        return
    user = locking.lock_user(membership.user_id)
    if user is None:  # a deactivated account: refuse rather than leave its authenticator trusted
        if mfa.self_made(User.objects.get(pk=membership.user_id)):
            raise MemberInactiveError("Reactivate the account before granting this role")
        return
    if mfa.self_made(user):
        mfa.admin_reset(user, actor=actor, reason="role_granted")
    elif not mfa.is_enabled(user):  # a login without a second factor must not carry the new role
        tokens.invalidate_all_tokens(user, tokens.REVOKED_BY_ROLE)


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
    _emit(event, actor, membership, None)
    _apply_mfa_role(membership, actor)
    return membership


@_service
def create_membership(
    *, actor: User, user: User, role: str, can_approve_risky: bool = False
) -> Membership:
    """Add `user` to the current tenant. The actor must be an admin of that tenant."""
    needs = (Action.MANAGE_APPROVAL_FLAGS,) if can_approve_risky else ()
    locked = _lock(actor, None, *needs)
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


@dataclass(frozen=True)
class BootstrapReport:
    """What bootstrap_first_admin did (or, with dry_run, would do). Never holds credentials."""

    tenant_id: int
    tenant_slug: str
    user_id: int
    dry_run: bool
    membership_id: int | None  # None on a dry run: nothing was written
    audit_event_id: int | None  # None on a dry run: nothing was written

    def lines(self) -> list[str]:
        """Human-readable output for the management command (labels live here)."""
        written = "-" if self.dry_run else None
        return [
            f"mode: {'DRY RUN, nothing written' if self.dry_run else 'applied'}",
            f"tenant: {self.tenant_slug} (id {self.tenant_id})",
            f"user id: {self.user_id}",
            f"membership id: {written or self.membership_id}",
            f"audit event id: {written or self.audit_event_id}",
            "role: admin",
        ]


def _find_tenant(ref: str) -> Tenant:
    """Tenant by slug, or by numeric id. Tenant is the unscoped model; no all_tenants bypass."""
    ref = (ref or "").strip()
    if not ref:
        raise BootstrapRefused("tenant_not_found", "A tenant slug or id is required")
    by_slug = Tenant.objects.filter(slug=ref).first()
    by_id = Tenant.objects.filter(pk=int(ref)).first() if ref.isascii() and ref.isdigit() else None
    if by_slug is not None and by_id is not None and by_slug.pk != by_id.pk:
        raise BootstrapRefused(
            "tenant_ambiguous",
            f"{ref!r} is the slug of tenant {by_slug.pk} and the id of tenant {by_id.pk}; "
            "pass the slug of the one you mean.",
        )
    found = by_slug or by_id
    if found is None:
        raise BootstrapRefused("tenant_not_found", f"No tenant with slug or id {ref!r}")
    return found


def _find_user(email: str) -> User:
    cleaned = (email or "").strip().lower()
    user = User.objects.filter(email=cleaned).first() if cleaned else None
    if user is None:
        raise BootstrapRefused(
            "user_not_found",
            "No user with that email. This command does not create users.",
        )
    if not user.is_active:
        raise BootstrapRefused("user_inactive", f"User {user.pk} is not active")
    return user


def _bootstrap_checked(tenant: Tenant, user: User) -> Membership:
    """Run the service inside the tenant context; map its refusals to BootstrapRefused."""
    try:
        with tenant_context(tenant):
            return bootstrap_membership(user=user)
    except BootstrapNotAllowedError as exc:
        raise BootstrapRefused(
            "tenant_administered", f"Tenant {tenant.slug!r} already has an active admin"
        ) from exc
    except UserAlreadyMemberError as exc:
        existing = Membership.own_access.resolve_for(user)
        where = (
            "this tenant"
            if existing is not None and existing.tenant_id == tenant.pk
            else "another tenant"
        )
        raise BootstrapRefused(
            "user_already_member", f"User {user.pk} is already a member of {where}"
        ) from exc
    except MembershipConflictError as exc:
        raise BootstrapRefused("conflict", f"{exc} Nothing was written.") from exc


def bootstrap_first_admin(*, tenant_ref: str, email: str, dry_run: bool = False) -> BootstrapReport:
    """Entry point for the bootstrap_membership management command (S2-18).

    Resolves the tenant (slug or id) and the existing user (by email; never creates
    one), then calls bootstrap_membership inside tenant_context(tenant). Every refusal
    raises BootstrapRefused and writes nothing. With dry_run every check and the write
    itself run in a transaction that is then rolled back, so nothing persists, the audit
    event included. Not for request handling.
    """
    tenant = _find_tenant(tenant_ref)
    if not tenant.is_active:
        raise BootstrapRefused("tenant_inactive", f"Tenant {tenant.slug!r} is not active")
    user = _find_user(email)
    if dry_run:
        with transaction.atomic():
            _bootstrap_checked(tenant, user)
            transaction.set_rollback(True)
        return BootstrapReport(tenant.pk, tenant.slug, user.pk, True, None, None)
    created = _bootstrap_checked(tenant, user)
    try:
        with tenant_context(tenant):
            event = AuditEvent.objects.get(
                event_type="membership.bootstrapped",
                target_model=created._meta.label,
                target_id=str(created.pk),
            )
    except (ObjectDoesNotExist, MultipleObjectsReturned, DatabaseError) as exc:
        # The write is already committed, with its audit event in the same transaction.
        raise BootstrapReadbackFailed(
            f"The admin WAS created (tenant {tenant.slug!r} id {tenant.pk}, user id "
            f"{user.pk}, membership id {created.pk}) and its audit event was written in the "
            "same transaction, but the audit event id could not be read back "
            f"({type(exc).__name__}). Verify the event with event_type "
            f"'membership.bootstrapped' and target_id {created.pk}."
        ) from exc
    return BootstrapReport(tenant.pk, tenant.slug, user.pk, False, created.pk, event.pk)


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
    _commit_change("membership.role_changed", actor, target, before)
    _apply_mfa_role(target, actor)
    return target


@_service
def set_can_approve_risky(*, actor: User, membership_id: int, value: bool) -> Membership:
    target = _lock(actor, membership_id, Action.MANAGE_APPROVAL_FLAGS).require_target()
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
    # The event needs the saved row as its target, so it is written first; both are in
    # one transaction and roll back together.
    _emit("membership.removed", actor, target, before, after={})
    with service_writes():
        target.delete()


@_service
def set_require_mfa_for_all(*, actor: User, value: bool) -> Tenant:
    """Admin-only: require MFA for every user of the current tenant (FR-A4), or stop doing so.

    Approvers need MFA regardless (policy in accounts.mfa); this setting widens it to everyone.
    One transaction, tenant row locked, one audit event (`tenant.mfa_policy_changed`); a call
    that changes nothing raises NoChangeError and writes nothing. There is no HTTP endpoint for
    it yet (a settings screen task adds one); it takes effect at each user's next login.
    """
    _lock(actor, None, Action.MANAGE_SETTINGS)
    tenant = Tenant.objects.select_for_update().get(pk=get_current_tenant().pk)
    if tenant.require_mfa_for_all == value:
        raise NoChangeError("require_mfa_for_all already has that value")
    before = {"require_mfa_for_all": tenant.require_mfa_for_all}
    after = {"require_mfa_for_all": value}
    Tenant.objects.filter(pk=tenant.pk).update(require_mfa_for_all=value)
    tenant.require_mfa_for_all = value
    record_event(
        event_type="tenant.mfa_policy_changed",
        actor=actor,
        target=tenant,
        payload={"before": before, "after": after, "changes": diff_snapshots(before, after)},
    )
    return tenant


def set_tenant_currency(
    *, tenant_ref: str, currency_code: str, replace: bool = False
) -> tuple[Tenant, str | None]:
    """Entry point for the set_tenant_currency management command (S2-34).

    Names the one currency of a tenant's costs and prices. Nothing is converted, so once a
    currency is set another one relabels every stored amount: that needs `replace`. One
    transaction, one audit event without an actor (system action). Returns the tenant and its
    earlier currency. Raises BootstrapRefused, nothing written, otherwise.
    """
    if currency_code not in Currency.values:
        raise BootstrapRefused(
            "currency_unknown", f"{currency_code!r} is not one of {', '.join(Currency.values)}"
        )
    found = _find_tenant(tenant_ref)
    previous = found.currency_code
    if not found.is_active:
        raise BootstrapRefused("tenant_inactive", f"Tenant {found.slug!r} is not active")
    if previous == currency_code:
        raise BootstrapRefused("no_change", f"The currency is already {currency_code}")
    if previous is not None and not replace:
        raise BootstrapRefused(
            "currency_already_set",
            f"The currency is {previous}. Amounts are not converted: pass --replace only if "
            f"they were in {currency_code} all along",
        )
    before, after = {"currency_code": previous}, {"currency_code": currency_code}
    with transaction.atomic(), tenant_context(found):
        # Only over the value that was checked above, so no lock is needed: of two runs at once
        # the second changes nothing.
        unchanged = Tenant.objects.filter(pk=found.pk, is_active=True, currency_code=previous)
        if unchanged.update(currency_code=currency_code) != 1:
            raise BootstrapRefused("conflict", "The tenant changed meanwhile. Nothing was written.")
        record_event(
            event_type="tenant.currency_changed",
            actor=None,
            target=found,
            payload={"before": before, "after": after, "changes": diff_snapshots(before, after)},
        )
    return found, previous


def set_tenant_chronos2(*, tenant_ref: str, enabled: bool) -> Tenant:
    """Entry point for the set_tenant_chronos2 management command (S3-04).

    Allows or stops Chronos-2 for one tenant's forecasts. One transaction, one audit event without
    an actor (system action). Raises BootstrapRefused, nothing written, otherwise.
    """
    found = _find_tenant(tenant_ref)
    if not found.is_active:
        raise BootstrapRefused("tenant_inactive", f"Tenant {found.slug!r} is not active")
    before, after = {"chronos2_enabled": not enabled}, {"chronos2_enabled": enabled}
    with transaction.atomic(), tenant_context(found):
        # Changes a row only if it still has the other value, so two runs at once record one event.
        other = Tenant.objects.filter(pk=found.pk, is_active=True, chronos2_enabled=not enabled)
        if other.update(chronos2_enabled=enabled) != 1:
            raise BootstrapRefused(
                "no_change", f"Chronos-2 is already {'on' if enabled else 'off'}"
            )
        record_event(
            event_type="tenant.chronos2_changed",
            actor=None,
            target=found,
            payload={"before": before, "after": after, "changes": diff_snapshots(before, after)},
        )
    return found


def set_tenant_country(*, tenant_ref: str, country_code: str) -> tuple[Tenant, str | None]:
    """Entry point for the set_tenant_country management command (S4-02).

    Chooses the country whose public holidays the tenant's forecasts may use, from the next run on.
    Stored forecasts keep the values they were made with. One transaction, one audit event without
    an actor (system action). Returns the tenant and its earlier country. Raises BootstrapRefused,
    nothing written, otherwise.
    """
    if country_code not in supported_countries():
        raise BootstrapRefused(
            "country_unknown",
            f"There is no holiday calendar for {country_code!r}. Give a two-letter code, as in DO",
        )
    found = _find_tenant(tenant_ref)
    previous = found.country_code
    if not found.is_active:
        raise BootstrapRefused("tenant_inactive", f"Tenant {found.slug!r} is not active")
    if previous == country_code:
        raise BootstrapRefused("no_change", f"The country is already {country_code}")
    before, after = {"country_code": previous}, {"country_code": country_code}
    with transaction.atomic(), tenant_context(found):
        # Only over the value that was read above, so of two runs at once the second does nothing.
        unchanged = Tenant.objects.filter(pk=found.pk, is_active=True, country_code=previous)
        if unchanged.update(country_code=country_code) != 1:
            raise BootstrapRefused("conflict", "The tenant changed meanwhile. Nothing was written.")
        record_event(
            event_type="tenant.country_changed",
            actor=None,
            target=found,
            payload={"before": before, "after": after, "changes": diff_snapshots(before, after)},
        )
    return found, previous


def set_tenant_exchange_rate(*, tenant_ref: str, currency: str | None) -> tuple[Tenant, str | None]:
    """Entry point for the set_tenant_exchange_rate management command (S4-03).

    Chooses the exchange rate that the tenant's forecasts may use from the next run on, or none. One
    transaction, one audit event without an actor (system action). Returns the tenant and its
    earlier choice. Raises BootstrapRefused, nothing written, otherwise.
    """
    if currency is not None and currency not in RateCurrency.values:
        raise BootstrapRefused(
            "currency_unknown", f"{currency!r} is not one of {', '.join(RateCurrency.values)}"
        )
    found = _find_tenant(tenant_ref)
    previous = found.exchange_rate_currency
    if not found.is_active:
        raise BootstrapRefused("tenant_inactive", f"Tenant {found.slug!r} is not active")
    if previous == currency:
        raise BootstrapRefused("no_change", f"The exchange rate is already {currency or 'none'}")
    before, after = {"exchange_rate_currency": previous}, {"exchange_rate_currency": currency}
    with transaction.atomic(), tenant_context(found):
        # Only over the value that was read above, so of two runs at once the second does nothing.
        unchanged = Tenant.objects.filter(
            pk=found.pk, is_active=True, exchange_rate_currency=previous
        )
        if unchanged.update(exchange_rate_currency=currency) != 1:
            raise BootstrapRefused("conflict", "The tenant changed meanwhile. Nothing was written.")
        record_event(
            event_type="tenant.exchange_rate_changed",
            actor=None,
            target=found,
            payload={"before": before, "after": after, "changes": diff_snapshots(before, after)},
        )
    return found, previous


# ---- MFA of a member: enrolment link and reset (S2-26) -------------------------------------------
#
# Lock order: the membership rows (`_lock`), then the user row (`locking.lock_user`), then the
# order in accounts/locking.py. Nothing locks a membership row after a user row.


def _lock_active_user(membership: Membership) -> User:
    """The user behind `membership`, row locked; refused unless user and membership are active."""
    user = locking.lock_user(membership.user_id) if membership.is_active else None
    if user is None:
        raise MemberInactiveError("The member is not active in this tenant")
    return user


def _lock_mfa_target(actor: User, membership_id: int) -> User:
    target = _lock(actor, membership_id).require_target()
    _no_self(actor, target)
    return _lock_active_user(target)


def _issue_link(user: User, actor: User | None) -> enrolment_links.IssuedLink:
    if mfa.is_enabled(user):
        raise mfa.MfaAlreadyEnabled("MFA is already enabled; reset it first")
    return enrolment_links.issue(user, actor=actor)


@_service
def issue_mfa_enrolment_link(*, actor: User, membership_id: int) -> enrolment_links.IssuedLink:
    """Admin-only: a one-time link for another member who has no MFA yet. It ends any earlier
    link. The caller enforces the admin's own re-authentication (password, and step-up)."""
    return _issue_link(_lock_mfa_target(actor, membership_id), actor)


@_service
def reset_member_mfa(*, actor: User, membership_id: int) -> enrolment_links.IssuedLink:
    """Admin-only: remove another member's authenticator and recovery codes, end their sessions
    and issue the link they need to enrol again. All of it happens, or none of it."""
    user = _lock_mfa_target(actor, membership_id)
    mfa.admin_reset(user, actor=actor)
    return _issue_link(user, actor)


def operator_mfa_link(
    *, tenant_ref: str, email: str, reset: bool = False
) -> enrolment_links.IssuedLink:
    """Entry point for the `mfa_enrolment_link` management command, for a tenant whose only
    administrator cannot sign in (nobody else could issue the link). No acting user: the audit
    events have no actor. Refusals raise BootstrapRefused and write nothing. Not for requests.
    """
    tenant = _find_tenant(tenant_ref)
    if not tenant.is_active:
        raise BootstrapRefused("tenant_inactive", f"Tenant {tenant.slug!r} is not active")
    user = _find_user(email)
    with tenant_context(tenant), transaction.atomic():
        membership = Membership.objects.select_for_update().filter(user_id=user.pk).first()
        if membership is None:
            raise BootstrapRefused(
                "not_a_member", f"User {user.pk} is not a member of tenant {tenant.slug!r}"
            )
        try:
            locked = _lock_active_user(membership)
            if reset:
                mfa.admin_reset(locked, actor=None)
            return _issue_link(locked, None)
        except MemberInactiveError as exc:
            raise BootstrapRefused("member_inactive", str(exc)) from exc
        except mfa.MfaAlreadyEnabled as exc:
            raise BootstrapRefused("mfa_already_enabled", "Pass --reset to remove it") from exc
        except mfa.MfaNotEnabled as exc:
            raise BootstrapRefused("mfa_not_enabled", "Nothing to reset; omit --reset") from exc
