"""AuditEvent: the append-only audit log (FR-A5, NFR-4, CLAUDE.md rule 5).

Append-only is enforced at three layers, so no single bypass defeats it:

1. Python: save() on an existing row, delete(), and QuerySet.update()/delete()/
   bulk_update()/bulk_create() raise AppendOnlyViolation. This includes the
   unscoped all_tenants() queryset.
2. Database triggers (migration 0002) that RAISE on UPDATE, DELETE and (Postgres)
   TRUNCATE. They hold for every role, including the table owner.
3. Privileges: the application role should hold only SELECT and INSERT on the
   table (NFR-4). See audit/README.md. A test proves the database refuses UPDATE
   and DELETE for such a role.

Create events only through `audit.services.record_event`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.utils import timezone
from tenants.exceptions import TenantScopingError
from tenants.models import (
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
    UnscopedTenantQuerySet,
    _check_objs,
)

from .context import is_write_allowed
from .exceptions import AppendOnlyViolation, AuditWriteForbidden


def _refuse(what: str) -> AppendOnlyViolation:
    return AppendOnlyViolation(f"AuditEvent is append-only: {what} is not allowed.")


class _AppendOnlyMixin:
    def update(self, **kwargs: Any) -> int:
        raise _refuse("QuerySet.update()")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise _refuse("QuerySet.delete()")

    def bulk_update(self, objs: Iterable[Any], fields: Iterable[str], *a: Any, **k: Any) -> int:
        raise _refuse("QuerySet.bulk_update()")

    def bulk_create(self, objs: Iterable[Any], *args: Any, **kwargs: Any) -> list[Any]:
        raise _refuse("bulk_create() (use audit.services.record_event)")

    def update_or_create(self, *args: Any, **kwargs: Any) -> Any:
        raise _refuse("update_or_create()")


class AuditQuerySet(_AppendOnlyMixin, TenantQuerySet["AuditEvent"]):
    pass


class UnscopedAuditQuerySet(_AppendOnlyMixin, UnscopedTenantQuerySet["AuditEvent"]):
    pass


class AuditManager(TenantManager["AuditEvent"]):
    def get_queryset(self) -> AuditQuerySet:
        from tenants.context import get_current_tenant

        tenant = get_current_tenant()
        return AuditQuerySet(self.model, using=self._db).filter(tenant_id=tenant.pk)

    def all_tenants(self) -> UnscopedAuditQuerySet:
        if hasattr(self, "instance"):
            raise TenantScopingError("all_tenants() on a related manager ignores the relation")
        return UnscopedAuditQuerySet(self.model, using=self._db)


class AuditEvent(TenantOwnedModel):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,  # SET_NULL/CASCADE would UPDATE/DELETE audit rows
        related_name="+",
        help_text="Null for system actions (jobs, imports run by the system).",
    )
    event_type = models.CharField(max_length=100, db_index=True)
    target_model = models.CharField(max_length=100, blank=True, help_text="app_label.ModelName")
    target_id = models.CharField(max_length=64, blank=True)
    payload = models.JSONField(default=dict, encoder=DjangoJSONEncoder)
    correlation_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)

    objects: AuditManager = AuditManager()

    class Meta(TenantOwnedModel.Meta):
        ordering = ["id"]
        indexes = [
            models.Index(fields=["tenant", "created_at"], name="audit_tenant_created_idx"),
            models.Index(fields=["tenant", "target_model", "target_id"], name="audit_target_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.target_model}#{self.target_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise _refuse("save() on an existing event")
        if kwargs.get("update_fields"):
            raise _refuse("save(update_fields=...)")
        self._require_service()
        kwargs["force_insert"] = True  # never let a preset pk turn into an UPDATE
        super().save(*args, **kwargs)

    def save_base(self, *args: Any, **kwargs: Any) -> None:
        """Also guarded: save_base skips save() and would skip the tenant check."""
        if not self._state.adding:
            raise _refuse("save_base() on an existing event")
        if not kwargs.get("force_insert"):
            raise _refuse("save_base() without force_insert")
        self._require_service()
        _check_objs([self])
        super().save_base(*args, **kwargs)

    def _require_service(self) -> None:
        if not is_write_allowed():
            raise AuditWriteForbidden(
                "AuditEvent can only be created through audit.services.record_event()."
            )

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise _refuse("delete()")
