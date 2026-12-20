"""Custom user, and the Membership that ties a user to a tenant with a role.

Classification for the tenants system checks (E001-E004): User and Membership are
NOT TenantOwnedModel and are listed in settings.TENANT_EXEMPT_MODELS. They cannot
be tenant-scoped, because TenantMiddleware resolves the tenant by reading the
user's Membership before any tenant context exists (a scoped manager would raise
TenantContextMissing). They are still isolated: a user only ever reaches their own
membership (`User.get_active_membership`), and listing members of a tenant goes
through `Membership.objects.in_current_tenant()`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models.functions import Lower
from tenants.context import get_current_tenant
from tenants.models import Tenant

from .roles import Role


class DenialReason(StrEnum):
    """Why an authenticated user has no active tenant (machine-readable)."""

    USER_INACTIVE = "user_inactive"
    NO_MEMBERSHIP = "no_membership"
    MEMBERSHIP_INACTIVE = "membership_inactive"
    TENANT_INACTIVE = "tenant_inactive"


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    def _create(self, email: str, password: str | None, **extra: Any) -> User:
        email = (email or "").strip()
        if not email:
            raise ValueError("An email address is required")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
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
        return self.get(email__iexact=username)


class User(AbstractBaseUser, PermissionsMixin):
    """Platform user. Email is the username. Tenant access comes from Membership only.

    is_superuser / is_staff grant no tenant access: a superuser without an active
    Membership is denied exactly like anyone else.
    """

    email = models.EmailField(max_length=254, unique=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)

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
        # Emails are stored lower-case so the unique constraint is case-insensitive.
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def _resolve_access(self) -> tuple[Membership | None, DenialReason | None]:
        """The single place that decides tenant access. Fails closed.

        Reads Membership through its plain manager on purpose: there is no tenant
        context yet when the middleware calls this.
        """
        if not self.is_active:
            return None, DenialReason.USER_INACTIVE
        membership = Membership.objects.for_user(self).select_related("tenant").first()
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


class MembershipQuerySet(models.QuerySet["Membership"]):
    def for_user(self, user: User) -> MembershipQuerySet:
        """The given user's own memberships (the only lookup besides in_current_tenant)."""
        return self.filter(user_id=user.pk)

    def in_current_tenant(self) -> MembershipQuerySet:
        """Memberships of the current tenant only. Raises TenantContextMissing without one."""
        return self.filter(tenant_id=get_current_tenant().pk)


class Membership(models.Model):
    """A user's role in a tenant. Not TenantOwnedModel (see module docstring).

    MVP rule (owner decision 2026-12-09): one tenant per user. The unique
    constraint on `user` enforces it in the database; dropping it later is the
    only change needed to allow several tenants per user.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=20, choices=[(r.value, r.name.title()) for r in Role])
    is_active = models.BooleanField(default=True)
    # Elevated approver permission (FR-F4): only used by the future approval task.
    can_approve_risky = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = MembershipQuerySet.as_manager()

    class Meta:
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
