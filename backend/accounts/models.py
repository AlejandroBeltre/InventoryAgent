"""Custom user, and the Membership that ties a user to a tenant with a role.

Classification for the tenants system checks (E001-E004): User is exempt (listed
in settings.TENANT_EXEMPT_MODELS; one account, at most one tenant). Membership is a
TenantOwnedModel: its default manager is tenant-scoped by structure. The one
read made before a tenant context exists (TenantMiddleware resolving the tenant)
goes through `Membership.own_access.resolve_for(user)`, a manager that exposes no
queryset and returns only that user's own membership. Writes go only through
accounts.services.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models.functions import Lower
from tenants.context import get_current_tenant
from tenants.exceptions import TenantScopingError
from tenants.models import Tenant, TenantManager, TenantOwnedModel, TenantQuerySet

from ._write_guard import require_service_write
from .emails import InvalidEmailAddress, clean_email_address, normalize_email_address
from .exceptions import MembershipImmutableError, MembershipWriteForbidden, UserHasMembershipError
from .roles import Role


class DenialReason(StrEnum):
    """Why an authenticated user has no active tenant (machine-readable)."""

    USER_INACTIVE = "user_inactive"
    NO_MEMBERSHIP = "no_membership"
    MEMBERSHIP_INACTIVE = "membership_inactive"
    TENANT_INACTIVE = "tenant_inactive"


class UserQuerySet(models.QuerySet["User"]):
    def delete(self) -> tuple[int, dict[str, int]]:
        """Refuse when any selected user has a membership (remove it via the service first)."""
        for user in self:
            _refuse_if_member(user)
        return super().delete()


def _refuse_if_member(user: User) -> None:
    if Membership.own_access.resolve_for(user) is not None:
        raise UserHasMembershipError(
            "A user with a membership cannot be deleted; remove the membership first"
        )


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    def get_queryset(self) -> UserQuerySet:
        return UserQuerySet(self.model, using=self._db)

    def _create(self, email: str, password: str | None, **extra: Any) -> User:
        try:
            email = clean_email_address(email or "")
        except InvalidEmailAddress as exc:
            raise ValueError(f"A valid email address is required ({exc.reason})") from exc
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra: Any) -> User:
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra: Any) -> User:
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        if not (extra["is_staff"] and extra["is_superuser"]):
            raise ValueError("A superuser needs is_staff=True and is_superuser=True")
        return self._create(email, password, **extra)

    def get_by_natural_key(self, username: str | None) -> User:
        return self.get(email=normalize_email_address(username or ""))


class User(AbstractBaseUser, PermissionsMixin):
    """Platform user. Email is the username. Tenant access comes from Membership only.

    is_superuser / is_staff grant no tenant access: a superuser without an active
    Membership is denied exactly like anyone else.
    """

    email = models.EmailField(max_length=254, unique=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)
    # Access and refresh tokens issued before this moment are refused (password change or
    # reset, "log out everywhere"). None means no cut-off has ever been set.
    token_valid_after = models.DateTimeField(null=True, blank=True)
    # S2-26: an administrator reset this user's MFA and they have not enrolled again yet. While
    # it is set, MFA is required (accounts.mfa.policy_for) and enrolling needs an enrolment
    # link, so a reset never leaves an account that the password alone can take over.
    mfa_reset_pending = models.BooleanField(default=False)
    # FR-G5: Spanish or English, chosen per user. Keep in step with settings.LANGUAGES
    # (a test pins it); a language change needs a migration, which is deliberate.
    locale = models.CharField(
        max_length=8, choices=[("en", "English"), ("es", "Español")], default="en"
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []  # type: ignore[misc]

    class Meta:
        constraints = [
            # unique=True is required by auth.E003; the Lower() constraint and the
            # check below keep it case-insensitive even for bulk/queryset writes.
            models.UniqueConstraint(Lower("email"), name="accounts_user_email_lower_unique"),
            models.CheckConstraint(
                condition=models.Q(email=Lower("email")) & models.Q(email__contains="@"),
                name="accounts_user_email_lower_valid",
            ),
        ]

    def __str__(self) -> str:
        return self.email

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Emails are stored in one normal form (NFKC, trimmed, lower-case) so the unique
        # constraint is case-insensitive and lookups compare like with like.
        self.email = normalize_email_address(self.email)
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        _refuse_if_member(self)
        return super().delete(*args, **kwargs)

    def _resolve_access(self) -> tuple[Membership | None, DenialReason | None]:
        """The single place that decides tenant access. Fails closed.

        Reads the membership through `Membership.own_access`, the single unscoped
        path: there is no tenant context yet when the middleware calls this.
        """
        if not self.is_active:
            return None, DenialReason.USER_INACTIVE
        membership = Membership.own_access.resolve_for(self)
        if membership is None:
            return None, DenialReason.NO_MEMBERSHIP
        if not membership.is_active:
            return None, DenialReason.MEMBERSHIP_INACTIVE
        if not membership.tenant.is_active:
            return None, DenialReason.TENANT_INACTIVE
        return membership, None

    def get_active_membership(self) -> Membership | None:
        """The user's membership if user, membership and tenant are all active."""
        return self._resolve_access()[0]

    def get_tenant_denial_reason(self) -> DenialReason | None:
        """None when access is allowed, else why it is not."""
        return self._resolve_access()[1]

    def get_active_tenant(self) -> Tenant | None:
        """Contract required by tenants.middleware.TenantMiddleware."""
        membership = self.get_active_membership()
        return membership.tenant if membership is not None else None


_IMMUTABLE_FIELDS = frozenset({"tenant", "tenant_id", "user", "user_id"})


class MembershipQuerySet(TenantQuerySet["Membership"]):
    """Scoped queryset. Writes are service-only; tenant and user can never change.

    A fresh queryset (no `query` passed) is filtered to the current tenant in
    __init__, so every route that builds one, including
    `Membership.objects._queryset_class(Membership)`, is scoped and raises
    TenantContextMissing without a tenant. Clones pass their own query and keep it.
    """

    def __init__(self, model: Any = None, query: Any = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(model, query, *args, **kwargs)
        if query is None:
            self.query.add_q(models.Q(tenant_id=get_current_tenant().pk))

    def for_user(self, user: User) -> MembershipQuerySet:
        """The given user's membership within the current tenant."""
        return self.filter(user_id=user.pk)

    def in_current_tenant(self) -> MembershipQuerySet:
        """Memberships of the current tenant (the manager already scopes; kept for clarity)."""
        return self.filter(tenant_id=get_current_tenant().pk)

    def update(self, **kwargs: Any) -> int:
        if _IMMUTABLE_FIELDS & kwargs.keys():
            raise MembershipImmutableError("tenant and user of a membership cannot be updated")
        require_service_write("update()")
        return super().update(**kwargs)

    def bulk_create(self, objs: Any, *args: Any, **kwargs: Any) -> list[Any]:
        require_service_write("bulk_create()")
        return super().bulk_create(objs, *args, **kwargs)

    def bulk_update(self, objs: Any, fields: Any, *args: Any, **kwargs: Any) -> int:
        field_list = list(fields)
        if _IMMUTABLE_FIELDS & set(field_list):
            raise MembershipImmutableError("tenant and user of a membership cannot be updated")
        require_service_write("bulk_update()")
        return super().bulk_update(objs, field_list, *args, **kwargs)

    def delete(self) -> tuple[int, dict[str, int]]:
        require_service_write("delete()")
        return super().delete()


class MembershipManager(TenantManager["Membership"]):
    """Default manager: tenant-scoped, with the Membership queryset guards."""

    _queryset_class = MembershipQuerySet

    def get_queryset(self) -> MembershipQuerySet:
        return MembershipQuerySet(self.model, using=self._db)

    def for_user(self, user: User) -> MembershipQuerySet:
        return self.get_queryset().for_user(user)

    def in_current_tenant(self) -> MembershipQuerySet:
        return self.get_queryset().in_current_tenant()


class OwnAccessManager(models.Manager["Membership"]):
    """The ONE unscoped path to Membership, for the access resolver only.

    It exposes no queryset: get_queryset() raises, and the only method returns a
    single instance, the given user's own membership. It cannot be used to list,
    filter or count memberships.
    """

    def get_queryset(self) -> Any:
        raise TenantScopingError(
            "Membership.own_access has no queryset; use resolve_for(user) in the access resolver."
        )

    def resolve_for(self, user: User) -> Membership | None:
        if not isinstance(user, User) or user.pk is None:
            raise TypeError("resolve_for() needs a saved User")
        found: Membership | None = (
            super().get_queryset().filter(user_id=user.pk).select_related("tenant").first()
        )
        return found


class Membership(TenantOwnedModel):
    """A user's role in a tenant. Tenant-scoped; writes only via accounts.services.

    MVP rule (owner decision 2026-12-09): one tenant per user. The unique
    constraint on `user` enforces it in the database (it is the one global unique
    constraint, listed in settings.TENANT_GLOBAL_UNIQUE_CONSTRAINTS); dropping it
    later is the only change needed to allow several tenants per user.
    """

    # PROTECT: a user cannot be deleted while a membership exists, so the deletion
    # collector never removes memberships behind the service guards. related_name="+"
    # also hides the reverse query name: `User.objects.filter(memberships__...)` is a
    # FieldError, because such joins would cross tenants (User is unscoped).
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=20, choices=[(r.value, r.name.title()) for r in Role])
    is_active = models.BooleanField(default=True)
    # Elevated approver permission (FR-F4): approving high-risk orders (proposals/decisions.py).
    can_approve_risky = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    # The scoped manager must be declared first: it becomes the default manager.
    objects: MembershipManager = MembershipManager()
    own_access = OwnAccessManager()

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(fields=["user"], name="accounts_membership_one_per_user"),
            models.CheckConstraint(
                condition=models.Q(role__in=[r.value for r in Role]),
                name="accounts_membership_role_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(can_approve_risky=False) | models.Q(role=Role.APPROVER.value),
                name="accounts_membership_elevated_only_approver",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}@{self.tenant_id}:{self.role}"

    def save_base(self, *args: Any, **kwargs: Any) -> None:
        # save() and every ORM write of an instance end here (also save_base() called
        # directly and fixtures). New rows must be real INSERTs, never an UPDATE of an
        # existing pk.
        require_service_write("save_base()")
        if self._state.adding and not kwargs.get("force_insert", False):
            if not (len(args) >= 2 and args[1]):  # (raw, force_insert, ...)
                raise MembershipWriteForbidden("A new Membership must be saved with force_insert")
        super().save_base(*args, **kwargs)

    def save(self, *args: Any, **kwargs: Any) -> None:
        require_service_write("save()")
        if self._state.adding:
            kwargs["force_insert"] = True
        else:
            stored = (
                Membership.objects.filter(pk=self.pk).values_list("tenant_id", "user_id").first()
            )
            if stored is None or stored != (self.tenant_id, self.user_id):
                raise MembershipImmutableError("tenant and user of a membership cannot change")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        require_service_write("delete()")
        return super().delete(*args, **kwargs)


class AuthThrottle(models.Model):
    """Attempt counters for rate limiting and lockout (S2-01). Not tenant data.

    One row per (scope, key). `key_hash` is a keyed HMAC of the identifier (an IP, an
    email, a user id), never the identifier itself, so the table holds no addresses.
    Kept in the database, not in the Django cache: the default cache is per-process,
    and the Redis cache is not configured for Django. The database is shared by every
    web process, survives restarts and needs no new infrastructure. Written only by
    accounts.throttle, outside any surrounding transaction so counts survive a failed
    request.

    `subject_hash` (S2-27) is an HMAC of the account a row is about ("" when none), so the
    per account and IP rows of one account can all be cleared when its password is reset.
    """

    scope = models.CharField(max_length=32)
    key_hash = models.CharField(max_length=64)
    subject_hash = models.CharField(max_length=64, blank=True, default="")
    window_started_at = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["scope", "key_hash"], name="accounts_throttle_unique")
        ]
        indexes = [
            models.Index(fields=["updated_at"], name="accounts_throttle_updated"),
            models.Index(fields=["scope", "subject_hash"], name="accounts_throttle_subject"),
        ]

    def __str__(self) -> str:
        return f"{self.scope}:{self.key_hash[:8]}"


class LoginFailureWindow(models.Model):
    """Failed password logins counted per fixed window before they reach the audit log (S2-27,
    S2-01 review F4). Not tenant data, not an audit table: rows are deleted once summarised.

    One row per (account, reason, client network, window). `user_id` is the account's id, or 0
    for an email that matches no account (nothing about an unknown email is stored, not even a
    hash). `ip_prefix` is the client's network truncated to /24 (IPv4) or /48 (IPv6), or
    "unknown" when the address could not be parsed. Written only by accounts.login_failures:
    each failure adds to its row; once the window has ended the row becomes ONE
    `auth.login_failed` event with the count and the first and last failure times, and the
    row is deleted in the same transaction.
    """

    user_id = models.BigIntegerField()  # 0: no such account. Not a foreign key on purpose.
    reason = models.CharField(max_length=32)
    ip_prefix = models.CharField(max_length=64)
    window_started_at = models.DateTimeField()
    window_ends_at = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    first_failed_at = models.DateTimeField()
    last_failed_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user_id", "reason", "ip_prefix", "window_started_at"],
                name="accounts_loginfailure_unique",
            )
        ]
        indexes = [models.Index(fields=["window_ends_at"], name="accounts_loginfailure_ends")]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.reason}:{self.ip_prefix}:{self.count}"


class RefreshTokenRecord(models.Model):
    """One issued refresh token (and the access tokens minted with it share its `jti`).

    Not tenant data. A family is the chain of tokens produced by one login through
    rotation. `rotated_at` is set when the token is exchanged; presenting a rotated or
    revoked token again is REUSE and revokes the whole family. Access tokens carry the
    same `jti`, so revoking the record also ends the access tokens made with it at once.
    The token strings themselves are never stored.
    """

    jti = models.CharField(max_length=32, unique=True)
    family_id = models.CharField(max_length=32, db_index=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    family_started_at = models.DateTimeField()
    rotated_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=40, blank=True, default="")
    # S2-02: when this login last proved a second factor (login, or the step-up endpoint).
    # Kept here, in the database, never in the token. The step-up check reads the newest
    # value over the whole family, so a refresh rotation does not lose it.
    mfa_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["expires_at"], name="accounts_refresh_expires")]

    def __str__(self) -> str:
        return f"{self.family_id[:8]}/{self.jti[:8]}"


class MfaEnrolmentLinkQuerySet(TenantQuerySet["MfaEnrolmentLink"]):
    def live(self, now: datetime) -> MfaEnrolmentLinkQuerySet:
        """Not used, not replaced and not expired."""
        return self.filter(used_at__isnull=True, revoked_at__isnull=True, expires_at__gt=now)


class MfaEnrolmentLinkManager(TenantManager["MfaEnrolmentLink"]):
    def get_queryset(self) -> MfaEnrolmentLinkQuerySet:
        tenant = get_current_tenant()
        return MfaEnrolmentLinkQuerySet(self.model, using=self._db).filter(tenant_id=tenant.pk)

    def live(self, now: datetime) -> MfaEnrolmentLinkQuerySet:
        return self.get_queryset().live(now)


class MfaEnrolmentLink(TenantOwnedModel):
    """A one-time link that lets one user set up MFA (S2-26). Tenant-owned: an administrator of
    the tenant issues it. Only the SHA-256 of its 256-bit token is stored. Written only by
    accounts.enrolment_links, with the user row locked; who issued it is in the audit log.
    """

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    token_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects: MfaEnrolmentLinkManager = MfaEnrolmentLinkManager()

    class Meta(TenantOwnedModel.Meta):
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "token_hash"], name="accounts_mfalink_token_unique"
            ),
            models.UniqueConstraint(
                fields=["tenant", "user"],
                condition=models.Q(used_at__isnull=True, revoked_at__isnull=True),
                name="accounts_mfalink_one_open_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"mfa-link:{self.user_id}"


class MfaCredential(models.Model):
    """A user's TOTP authenticator (S2-02). Not tenant data: the account is not tenant-owned.

    Two phases: a row with `confirmed_at` NULL is a PENDING enrolment (it enables nothing and
    locks nobody out); a valid code turns it into an active credential. The secret exists only
    sealed (`accounts.mfa_crypto`): `secret_encrypted` is Fernet ciphertext under the key named
    by `key_id`. `last_used_step` is the newest TOTP time step ever accepted, so a code (or a
    step before it) can never be used twice. Written only by accounts.mfa.

    S2-26: `enrolment_link` is the one-time link a pending enrolment was started with (None when
    policy did not ask for one). The `replacement_*` fields hold the sealed secret of a NEW
    authenticator while the active one keeps working; they are set and cleared together.
    """

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="+")
    key_id = models.CharField(max_length=32)
    secret_encrypted = models.TextField()
    created_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_used_step = models.BigIntegerField(null=True, blank=True)
    enrolment_link = models.ForeignKey(
        MfaEnrolmentLink, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    replacement_key_id = models.CharField(max_length=32, blank=True, default="")
    replacement_secret_encrypted = models.TextField(blank=True, default="")
    replacement_started_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    replacement_started_at__isnull=True,
                    replacement_key_id="",
                    replacement_secret_encrypted="",
                )
                | (
                    models.Q(replacement_started_at__isnull=False, confirmed_at__isnull=False)
                    & ~models.Q(replacement_key_id="")
                    & ~models.Q(replacement_secret_encrypted="")
                ),
                name="accounts_mfacredential_replacement_whole",
            )
        ]

    def __str__(self) -> str:
        return f"mfa:{self.user_id}"

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None


class MfaRecoveryCode(models.Model):
    """One single-use recovery code. Only a salted hash is stored (never the code).

    The codes carry 80 bits of randomness, so a salted HMAC-SHA-256 is enough against a
    database dump (nothing to brute force) and cheap enough to check ten of them per attempt.
    `used_at` is set by a conditional UPDATE, so two parallel uses of one code cannot both win.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    salt = models.CharField(max_length=32)
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "used_at"], name="accounts_recovery_user_used")]

    def __str__(self) -> str:
        return f"recovery:{self.user_id}"


class MfaChallenge(models.Model):
    """The record behind an `mfa_challenge` token (issued after a correct password).

    `purpose` is `verify` (the user has MFA: a code is needed) or `enroll` (policy requires
    MFA and none is set up: the token reaches only the enrolment endpoints). Single use:
    `consumed_at` is set by a conditional UPDATE when the login completes. Short lived.
    """

    VERIFY = "verify"
    ENROLL = "enroll"

    jti = models.CharField(max_length=32, unique=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    purpose = models.CharField(max_length=10)
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(purpose__in=["verify", "enroll"]),
                name="accounts_mfachallenge_purpose_valid",
            )
        ]
        indexes = [models.Index(fields=["expires_at"], name="accounts_mfachallenge_expires")]

    def __str__(self) -> str:
        return f"challenge:{self.purpose}:{self.jti[:8]}"
