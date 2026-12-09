from __future__ import annotations

from collections.abc import Iterable
from typing import Any, TypeVar

from django.db import models

from .context import get_current_tenant
from .exceptions import TenantMismatch, TenantScopingError


class Tenant(models.Model):
    """A customer organisation. Not itself tenant-owned."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=63, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.slug


_M = TypeVar("_M", bound="TenantOwnedModel")


def _check_objs[T: TenantOwnedModel](objs: Iterable[T]) -> list[T]:
    """Fill an unset tenant from the context; reject any other tenant."""
    current = get_current_tenant()
    checked = list(objs)
    for obj in checked:
        if obj.tenant_id is None:
            obj.tenant_id = current.pk
        elif obj.tenant_id != current.pk:
            raise TenantMismatch(
                f"{type(obj).__name__} belongs to tenant {obj.tenant_id}, "
                f"current tenant is {current.pk}"
            )
    return checked


class TenantQuerySet(models.QuerySet[_M]):
    """Queryset returned by the tenant-scoped manager."""

    def bulk_create(self, objs: Iterable[Any], *args: Any, **kwargs: Any) -> list[Any]:
        return super().bulk_create(_check_objs(objs), *args, **kwargs)

    def bulk_update(
        self, objs: Iterable[_M], fields: Iterable[str], *args: Any, **kwargs: Any
    ) -> int:
        if "tenant" in fields or "tenant_id" in fields:
            raise TenantScopingError("The tenant field cannot be updated")
        return super().bulk_update(_check_objs(objs), fields, *args, **kwargs)

    def update(self, **kwargs: Any) -> int:
        if "tenant" in kwargs or "tenant_id" in kwargs:
            raise TenantScopingError("The tenant field cannot be updated")
        return super().update(**kwargs)


class UnscopedTenantQuerySet(models.QuerySet[_M]):
    """Queryset from all_tenants(). Deliberately not scoped; see all_tenants()."""


class TenantManager(models.Manager[_M]):
    """Default manager: every query is filtered by the current tenant.

    Raises TenantContextMissing when no tenant is set. Never falls back to an
    all-tenant query.
    """

    def get_queryset(self) -> TenantQuerySet[_M]:
        tenant = get_current_tenant()
        return TenantQuerySet(self.model, using=self._db).filter(tenant_id=tenant.pk)

    def all_tenants(self) -> UnscopedTenantQuerySet[_M]:
        """UNSCOPED access across every tenant.

        For migrations, Django admin, and system jobs only. Grep for
        `all_tenants(` in review; any use in request-handling code is a bug.
        """
        return UnscopedTenantQuerySet(self.model, using=self._db)

    def raw(self, *args: Any, **kwargs: Any) -> Any:
        raise TenantScopingError(
            "raw() cannot be tenant-scoped. Use the ORM, or all_tenants() in a system job."
        )


class TenantOwnedModel(models.Model):
    """Abstract base for every tenant-owned model.

    Subclasses that declare their own Meta must inherit `TenantOwnedModel.Meta`
    so `base_manager_name` is kept; this makes forward foreign key access scoped.
    Tenant is PROTECT so deleting a tenant never cascades through scoped data.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+", editable=False)

    # Typed as Manager[Any]: django-stubs cannot bind a custom manager to each
    # subclass without per-model redeclaration. Runtime behaviour is unaffected.
    objects: TenantManager[Any] = TenantManager()
    tenant_id: int

    class Meta:
        abstract = True
        base_manager_name = "objects"

    def save(self, *args: Any, **kwargs: Any) -> None:
        _check_objs([self])
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        _check_objs([self])
        return super().delete(*args, **kwargs)

    def refresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        _check_objs([self])
        super().refresh_from_db(*args, **kwargs)
