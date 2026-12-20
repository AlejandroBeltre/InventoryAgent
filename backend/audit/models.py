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
from django.db.models.sql import Query
from django.utils import timezone
from tenants.exceptions import TenantScopingError
from tenants.models import (
    TenantManager,
    TenantOwnedModel,
    TenantQuerySet,
    UnscopedTenantQuerySet,
    _check_objs,
)

from .context import is_platform_write_allowed, is_write_allowed
from .exceptions import (
    AppendOnlyViolation,
    AuditWriteForbidden,
    PlatformAuditReadForbidden,
)


def _refuse(what: str, model_name: str = "AuditEvent") -> AppendOnlyViolation:
    return AppendOnlyViolation(f"{model_name} is append-only: {what} is not allowed.")


class _AppendOnlyMixin:
    model: Any

    def update(self, **kwargs: Any) -> int:
        raise _refuse("QuerySet.update()", self.model.__name__)

    def delete(self) -> tuple[int, dict[str, int]]:
        raise _refuse("QuerySet.delete()", self.model.__name__)

    def bulk_update(self, objs: Iterable[Any], fields: Iterable[str], *a: Any, **k: Any) -> int:
        raise _refuse("QuerySet.bulk_update()", self.model.__name__)

    def bulk_create(self, objs: Iterable[Any], *args: Any, **kwargs: Any) -> list[Any]:
        raise _refuse("bulk_create() (use the audit service)", self.model.__name__)

    def update_or_create(self, *args: Any, **kwargs: Any) -> Any:
        raise _refuse("update_or_create()", self.model.__name__)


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


# ---- PlatformAuditEvent: the append-only log for events with no tenant (S2-17) ------------


_NOT_READABLE = (
    "PlatformAuditEvent has no tenant scope, so it cannot be read through the normal manager. "
    "Platform-level reads use PlatformAuditEvent.objects.read_as_platform_operator(operator=...)."
)


class PlatformQuery(Query):
    """SQL query of a platform queryset; carries the unlock flag.

    `Query.clone()` copies the instance dict, so the flag survives every chained call
    (filter, order_by, slicing, values, ...) and nothing re-locks or unlocks it by accident.

    `as_sql` is the entry point Django uses when a query is embedded in ANOTHER query
    (`Exists(qs)`, `Subquery(qs)`, `field__in=qs`, OuterRef forms). Top-level execution never
    goes through it, so refusing here closes the subquery read path without touching inserts.
    """

    platform_unlocked = False

    def as_sql(self, compiler: Any, connection: Any) -> Any:
        if not self.platform_unlocked:
            raise PlatformAuditReadForbidden(_NOT_READABLE + " (used inside another query)")
        return super().as_sql(compiler, connection)

    def get_compiler(self, *args: Any, **kwargs: Any) -> Any:
        """Combinators (union, intersection, difference) compile each member through
        `get_compiler`, not `as_sql`. Every legitimate read of a locked queryset is refused
        earlier, so a compiler request on a locked query is itself a read."""
        if not self.platform_unlocked:
            raise PlatformAuditReadForbidden(_NOT_READABLE + " (compiled outside the read path)")
        return super().get_compiler(*args, **kwargs)


class PlatformAuditQuerySet(_AppendOnlyMixin, models.QuerySet["PlatformAuditEvent"]):
    """Refuses READS unless the queryset came from `read_as_platform_operator`.

    Two guards: materialisation (iteration, count, exists, get, first, values, aggregate,
    iterator, explain, contains) raises in the methods below, and embedding the queryset in
    another query (Exists, Subquery, __in) raises in `PlatformQuery.as_sql`. Inserts
    (`_insert`, used by save()) are not reads and stay open; they are gated by
    PlatformAuditEvent.save()/save_base(). Not covered at runtime: raw SQL, the internal base
    manager, historic models in migrations; the AST bans are the control for those.
    """

    def __init__(self, model: Any = None, query: Any = None, *args: Any, **kwargs: Any) -> None:
        super().__init__(model, query or PlatformQuery(model), *args, **kwargs)

    @property
    def _operator_read(self) -> bool:
        return bool(getattr(self.query, "platform_unlocked", False))

    def _unlock(self) -> PlatformAuditQuerySet:
        query: Any = self.query
        query.platform_unlocked = True
        return self

    def _raw_delete(self, using: Any) -> int:
        raise _refuse("_raw_delete()", "PlatformAuditEvent")

    def _require_read(self) -> None:
        if not self._operator_read:
            raise PlatformAuditReadForbidden(_NOT_READABLE)

    # Every way of materialising rows funnels through one of these.
    def _fetch_all(self) -> None:
        if self._result_cache is None:
            self._require_read()
        super()._fetch_all()

    def iterator(self, *args: Any, **kwargs: Any) -> Any:
        self._require_read()
        return super().iterator(*args, **kwargs)

    def aiterator(self, *args: Any, **kwargs: Any) -> Any:
        self._require_read()
        return super().aiterator(*args, **kwargs)

    def count(self) -> int:
        if self._result_cache is None:
            self._require_read()
        return super().count()

    def exists(self) -> bool:
        if self._result_cache is None:
            self._require_read()
        return super().exists()

    def contains(self, obj: Any) -> bool:
        self._require_read()
        return super().contains(obj)

    def aggregate(self, *args: Any, **kwargs: Any) -> Any:
        self._require_read()
        return super().aggregate(*args, **kwargs)

    def explain(self, *args: Any, **kwargs: Any) -> str:
        self._require_read()
        return super().explain(*args, **kwargs)


class PlatformAuditManager(models.Manager["PlatformAuditEvent"]):
    """Default manager: every read is refused unless explicitly unlocked.

    There is no tenant to scope by, so the manager cannot filter its way to safety the way
    TenantManager does. Instead it refuses, and exactly one named method opens reads.
    """

    def get_queryset(self) -> PlatformAuditQuerySet:
        return PlatformAuditQuerySet(self.model, using=self._db)

    def raw(self, *args: Any, **kwargs: Any) -> Any:
        raise PlatformAuditReadForbidden("raw() cannot be scoped; PlatformAuditEvent refuses it.")

    def read_as_platform_operator(self, *, operator: Any) -> PlatformAuditQuerySet:
        """The ONE read path. Greppable; the AST test allows it only inside audit/.

        Refused while a tenant context is active (a tenant request must never reach the
        platform log) and unless `operator` is a saved, active user. It does NOT decide who
        is a platform operator: that policy is open (see audit/README.md), so callers outside
        audit/ do not exist yet and the AST test keeps it that way.
        """
        from django.contrib.auth import get_user_model
        from tenants.context import get_current_tenant_or_none

        if get_current_tenant_or_none() is not None:
            raise PlatformAuditReadForbidden(
                "The platform audit log cannot be read inside a tenant context."
            )
        if not (
            isinstance(operator, get_user_model())
            and not operator._state.adding
            and operator.pk is not None
            and operator.is_active
        ):
            raise PlatformAuditReadForbidden("operator must be a saved, active user.")
        return self.get_queryset()._unlock()


class PlatformInternalManager(models.Manager["PlatformAuditEvent"]):
    """Django's BASE manager for PlatformAuditEvent. Not a public path.

    Django itself reads through `_base_manager` (deleting a user checks on_delete=PROTECT
    with `filter(actor__in=...)`, refresh_from_db). If it refused, every `user.delete()`
    would fail with the wrong error instead of ProtectedError. The cost is that anything
    holding the model class can read through it, so naming `_base_manager`, the model or
    this manager outside audit/ is banned by AST tests (tests/test_platform_audit.py). It is
    still append-only: updates, deletes and bulk writes are refused.
    """

    def get_queryset(self) -> PlatformAuditQuerySet:
        return PlatformAuditQuerySet(self.model, using=self._db)._unlock()

    def raw(self, *args: Any, **kwargs: Any) -> Any:
        raise PlatformAuditReadForbidden("raw() cannot be scoped; PlatformAuditEvent refuses it.")


class PlatformAuditEvent(models.Model):
    """Audit events that belong to no tenant. NOT tenant-owned, NOT tenant-scoped.

    Same three append-only layers as AuditEvent (Python, triggers in migration 0004,
    privileges), and writes only through `audit.services.record_platform_event`.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text="Null for system actions.",
    )
    event_type = models.CharField(max_length=100, db_index=True)
    target_model = models.CharField(max_length=100, blank=True, help_text="app_label.ModelName")
    target_id = models.CharField(max_length=64, blank=True)
    payload = models.JSONField(default=dict, encoder=DjangoJSONEncoder)
    correlation_id = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)

    objects: PlatformAuditManager = PlatformAuditManager()  # default manager: reads refused
    internal_reads: PlatformInternalManager = PlatformInternalManager()  # Django's base manager

    class Meta:
        ordering = ["id"]
        base_manager_name = "internal_reads"
        indexes = [
            models.Index(fields=["target_model", "target_id"], name="audit_platform_target_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.target_model}#{self.target_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise _refuse("save() on an existing event", "PlatformAuditEvent")
        if kwargs.get("update_fields"):
            raise _refuse("save(update_fields=...)", "PlatformAuditEvent")
        self._require_service()
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def save_base(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise _refuse("save_base() on an existing event", "PlatformAuditEvent")
        if not kwargs.get("force_insert"):
            raise _refuse("save_base() without force_insert", "PlatformAuditEvent")
        self._require_service()
        super().save_base(*args, **kwargs)

    def _require_service(self) -> None:
        if not is_platform_write_allowed():
            raise AuditWriteForbidden(
                "PlatformAuditEvent can only be created through "
                "audit.services.record_platform_event()."
            )

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise _refuse("delete()", "PlatformAuditEvent")
