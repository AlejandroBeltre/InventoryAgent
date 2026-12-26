"""Soft delete for tenant-owned records (S2-22, owner policy of 2026-12-21).

Users never delete. Support marks a record deleted through `support.services`, with a reason and
an audit event; the row stays in the database and can be restored. This module makes the marker
hard to misuse:

* `Model.objects`, related managers and `all_tenants()` return LIVE rows only. A deleted row
  behaves like one that does not exist (404, "does not exist", not counted).
* `Model.objects.with_deleted()` is the only way to reach deleted rows, and the only queryset that
  may write `deleted_at`. A test allows it in `support/services.py` alone.
* A hard delete is refused on every queryset and on the instance.
* A live row never points at a deleted one: support refuses to delete a record that live
  records use, and a database trigger (catalog/migrations/_soft_delete.py) refuses the write that
  loses a race against the deletion.

LIMIT: a join does not go through a manager. `Item.objects.filter(sales__date=...)`,
`Count("sales")` or `Max("stock_records__as_of_date")` DO see deleted sales and counts. Start
from the child instead (`Sale.objects...`, or a Subquery of it). Raw SQL must add
`deleted_at IS NULL` itself.

Uniqueness counts live rows only, so every UniqueConstraint of a soft-deletable model needs
`condition=LIVE` (system check tenants.E005).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, TypeVar

from django.db import models

from .context import get_current_tenant
from .exceptions import SoftDeleteViolation, TenantScopingError
from .models import (
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
    UnscopedTenantQuerySet,
)

LIVE = models.Q(deleted_at__isnull=True)
_USE_SUPPORT = "records are only marked deleted or restored through support.services."


class _NoHardDelete:
    model: Any

    def delete(self) -> tuple[int, dict[str, int]]:
        raise SoftDeleteViolation(f"{self.model.__name__} rows are never erased; {_USE_SUPPORT}")

    def _raw_delete(self, using: Any) -> int:
        raise SoftDeleteViolation(f"{self.model.__name__} rows are never erased; {_USE_SUPPORT}")


class _MarkerReadOnly(_NoHardDelete):
    """Refuses every queryset write of `deleted_at`."""

    def update(self, **kwargs: Any) -> int:
        self._refuse_marker(kwargs)
        result: int = super().update(**kwargs)  # type: ignore[misc]
        return result

    def bulk_update(self, objs: Iterable[Any], fields: Iterable[str], *a: Any, **k: Any) -> int:
        names = list(fields)
        self._refuse_marker(names)
        result: int = super().bulk_update(objs, names, *a, **k)  # type: ignore[misc]
        return result

    def bulk_create(
        self,
        objs: Iterable[Any],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Any = None,
        unique_fields: Any = None,
    ) -> list[Any]:
        rows = list(objs)
        self._refuse_marker(update_fields or ())
        if any(row.deleted_at is not None for row in rows):
            self._refuse_marker(("deleted_at",))
        created: list[Any] = super().bulk_create(  # type: ignore[misc]
            rows,
            batch_size=batch_size,
            ignore_conflicts=ignore_conflicts,
            update_conflicts=update_conflicts,
            update_fields=update_fields,
            unique_fields=unique_fields,
        )
        return created

    def _refuse_marker(self, names: Iterable[str]) -> None:
        if "deleted_at" in names:
            raise SoftDeleteViolation(f"{self.model.__name__}.deleted_at: {_USE_SUPPORT}")


_S = TypeVar("_S", bound="SoftDeletableModel")


class LiveQuerySet(_MarkerReadOnly, TenantQuerySet[_S]):
    """Rows of the current tenant that are not deleted."""


class UnscopedLiveQuerySet(_MarkerReadOnly, UnscopedTenantQuerySet[_S]):
    """Rows of every tenant that are not deleted. See TenantManager.all_tenants()."""


class WithDeletedQuerySet(_NoHardDelete, TenantQuerySet[_S]):
    """Every row of the current tenant, deleted ones included. Support only."""


class SoftDeleteManager(TenantManager[_S]):
    def get_queryset(self) -> LiveQuerySet[_S]:
        tenant = get_current_tenant()
        return LiveQuerySet(self.model, using=self._db).filter(LIVE, tenant_id=tenant.pk)

    def all_tenants(self) -> UnscopedLiveQuerySet[_S]:
        self._refuse_related("all_tenants()")
        return UnscopedLiveQuerySet(self.model, using=self._db).filter(LIVE)

    def with_deleted(self) -> WithDeletedQuerySet[_S]:
        """Tenant-scoped rows, deleted ones included. Only support/services.py may call this."""
        self._refuse_related("with_deleted()")
        tenant = get_current_tenant()
        return WithDeletedQuerySet(self.model, using=self._db).filter(tenant_id=tenant.pk)

    def _refuse_related(self, name: str) -> None:
        if hasattr(self, "instance"):
            raise TenantScopingError(
                f"{name} on a related manager would ignore the relation filter; "
                "call it on the model's own manager."
            )


class SoftDeletableModel(TenantOwnedModel):
    """Abstract base for client records that support may mark deleted.

    Who, when, why and the values at that moment are in the audit event. An ordinary save()
    cannot reach a deleted row: its UPDATE goes through the live-only base manager.
    """

    deleted_at = models.DateTimeField(null=True, blank=True, default=None, editable=False)

    objects: SoftDeleteManager[Any] = SoftDeleteManager()

    class Meta(TenantOwnedModel.Meta):
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.deleted_at is not None:
            raise SoftDeleteViolation(f"{type(self).__name__}.deleted_at: {_USE_SUPPORT}")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise SoftDeleteViolation(f"{type(self).__name__} rows are never erased; {_USE_SUPPORT}")
