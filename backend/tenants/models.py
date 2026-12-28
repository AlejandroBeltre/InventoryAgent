from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, ClassVar, TypeVar

from django.core.exceptions import FieldDoesNotExist
from django.db import models

from .context import get_current_tenant
from .exceptions import TenantMismatch, TenantScopingError


class Currency(models.TextChoices):
    """The currencies a tenant can use (S2-34), by ISO 4217 code."""

    DOP = "DOP", "DOP"
    USD = "USD", "USD"
    EUR = "EUR", "EUR"


class RateCurrency(models.TextChoices):
    """The currencies whose rate against the euro a forecast can use (S4-03). The European Central
    Bank must publish them; it has none for the Dominican peso."""

    USD = "USD", "USD"


class Tenant(models.Model):
    """A customer organisation. Not itself tenant-owned."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=63, unique=True)
    is_active = models.BooleanField(default=True)
    # FR-A4: require MFA for every user of the tenant (approvers always need it). Changed
    # only through accounts.services.set_require_mfa_for_all (admin only, audited).
    require_mfa_for_all = models.BooleanField(default=False)
    # The one currency of every cost and price of the tenant (owner decision Q8). It only names
    # them: nothing is ever converted. Null until it is chosen, and then no currency is shown:
    # never a guess. Changed only through accounts.services.set_tenant_currency (audited).
    currency_code = models.CharField(  # noqa: DJ001
        max_length=3, choices=Currency.choices, null=True, blank=True
    )
    # S3-04: whether this tenant's forecasts may use Chronos-2. Read by tenants.forecasters; changed
    # only through accounts.services.set_tenant_chronos2 (audited).
    chronos2_enabled = models.BooleanField(default=False)
    # S4-02: whose public holidays the forecasts may use, by ISO 3166-1 alpha-2 code. Null until it
    # is chosen, and then no forecast uses holidays: never a guess. Changed only through
    # accounts.services.set_tenant_country (audited).
    country_code = models.CharField(max_length=2, null=True, blank=True)  # noqa: DJ001
    # S4-03: the currency whose rate against the euro the forecasts may use. Null: no exchange rate.
    # Changed only through accounts.services.set_tenant_exchange_rate (audited).
    exchange_rate_currency = models.CharField(  # noqa: DJ001
        max_length=3, choices=RateCurrency.choices, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                name="tenants_tenant_exchange_rate_known",
                condition=models.Q(exchange_rate_currency__isnull=True)
                | models.Q(exchange_rate_currency__in=RateCurrency.values),
            ),
            models.CheckConstraint(
                name="tenants_tenant_country_format",
                condition=models.Q(country_code__isnull=True)
                | models.Q(country_code__regex=r"^[A-Z]{2}$"),
            ),
            models.CheckConstraint(
                name="tenants_tenant_currency_known",
                condition=models.Q(currency_code__isnull=True)
                | models.Q(currency_code__in=Currency.values),
            ),
        ]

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


def _validate_foreign_keys(
    objs: Sequence[TenantOwnedModel], only: Iterable[str] | None = None
) -> None:
    """Require every forward FK to a tenant-owned model to point at a current-tenant row.

    Joins (select_related, F(), widget__x lookups) bypass the manager, so a link to
    another tenant's row must never be stored. The existence check goes through the
    scoped default manager, so a foreign or missing target is rejected.
    """
    only_names = set(only) if only is not None else None
    by_model: dict[type[TenantOwnedModel], list[TenantOwnedModel]] = {}
    for obj in objs:
        by_model.setdefault(type(obj), []).append(obj)
    for model, group in by_model.items():
        for field in model._meta.concrete_fields:
            if field.name == "tenant" or not (field.many_to_one or field.one_to_one):
                continue
            related = field.related_model
            if not (isinstance(related, type) and issubclass(related, TenantOwnedModel)):
                continue
            if only_names is not None and not ({field.name, field.attname} & only_names):
                continue
            values = {getattr(o, field.attname) for o in group} - {None}
            if not values:
                continue
            _assert_targets_in_tenant(model, field, values)


def _assert_targets_in_tenant(model: type[models.Model], field: Any, values: set[Any]) -> None:
    """Raise TenantMismatch unless every value is a current-tenant target of `field`."""
    related = field.related_model
    target = field.target_field.name
    found = set(
        related._default_manager.filter(**{f"{target}__in": values}).values_list(target, flat=True)
    )
    missing = values - found
    if missing:
        raise TenantMismatch(
            f"{model.__name__}.{field.name} points at {related.__name__} "
            f"{sorted(map(str, missing))}, not found in the current tenant"
        )


def _tenant_fk_updates(model: type[models.Model], kwargs: dict[str, Any]) -> list[tuple[Any, Any]]:
    """Return (field, value) for update() kwargs naming an FK to a tenant-owned model."""
    result: list[tuple[Any, Any]] = []
    for key, value in kwargs.items():
        try:
            field = model._meta.get_field(key)
        except FieldDoesNotExist:
            continue
        if not (field.concrete and (field.many_to_one or field.one_to_one)):
            continue
        related = field.related_model
        if isinstance(related, type) and issubclass(related, TenantOwnedModel):
            result.append((field, value))
    return result


def _update_fk_values(field: Any, value: Any) -> set[Any]:
    """The target values an update() kwarg would store; expressions are refused."""
    if value is None:
        return set()
    if hasattr(value, "resolve_expression"):
        raise TenantScopingError(
            f"update({field.name}=<expression>) cannot be tenant-validated; "
            "assign a plain id or instance."
        )
    if isinstance(value, models.Model):
        value = getattr(value, field.target_field.attname)
    return {value}


class _NoUpsert(models.QuerySet[_M]):
    """Refuses bulk_create(update_conflicts=True): the database picks the row to overwrite by the
    conflicting key, so it can be another tenant's row or a deleted one, and nothing is audited."""

    def bulk_create(
        self,
        objs: Iterable[Any],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Any = None,
        unique_fields: Any = None,
    ) -> list[Any]:
        if update_conflicts or update_fields or unique_fields:
            raise TenantScopingError(
                "bulk_create(update_conflicts=True) can overwrite a row outside this queryset; "
                "read the existing rows and update them."
            )
        return super().bulk_create(objs, batch_size, ignore_conflicts)


class TenantQuerySet(_NoUpsert[_M]):
    """Queryset returned by the tenant-scoped manager."""

    def bulk_create(self, objs: Iterable[Any], *args: Any, **kwargs: Any) -> list[Any]:
        checked = _check_objs(objs)
        _validate_foreign_keys(checked)
        return super().bulk_create(checked, *args, **kwargs)

    def extra(self, *args: Any, **kwargs: Any) -> Any:
        raise TenantScopingError("extra() injects raw SQL and cannot be tenant-scoped")

    def bulk_update(
        self, objs: Iterable[_M], fields: Iterable[str], *args: Any, **kwargs: Any
    ) -> int:
        if "tenant" in fields or "tenant_id" in fields:
            raise TenantScopingError("The tenant field cannot be updated")
        field_list = list(fields)
        checked = _check_objs(objs)
        _validate_foreign_keys(checked, only=field_list)
        return super().bulk_update(checked, field_list, *args, **kwargs)

    def update(self, **kwargs: Any) -> int:
        if "tenant" in kwargs or "tenant_id" in kwargs:
            raise TenantScopingError("The tenant field cannot be updated")
        for field, value in _tenant_fk_updates(self.model, kwargs):
            values = _update_fk_values(field, value)
            if values:
                _assert_targets_in_tenant(self.model, field, values)
        return super().update(**kwargs)


class UnscopedTenantQuerySet(_NoUpsert[_M]):
    """Queryset from all_tenants(). Deliberately not scoped; see all_tenants().

    It still refuses to re-assign rows between tenants.
    """

    def update(self, **kwargs: Any) -> int:
        if "tenant" in kwargs or "tenant_id" in kwargs:
            raise TenantScopingError("The tenant field cannot be updated")
        # No current tenant to validate against, so FK targets cannot be checked.
        for field, value in _tenant_fk_updates(self.model, kwargs):
            if value is not None:
                raise TenantScopingError(
                    f"Unscoped update({field.name}=...) cannot validate the target's tenant; "
                    "only None is allowed. Use scoped save() inside tenant_context."
                )
        return super().update(**kwargs)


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
        A test fails on any call site not on its explicit allowlist. Not allowed on
        a related manager, where it would silently drop the relation filter.
        """
        if hasattr(self, "instance"):
            raise TenantScopingError(
                "all_tenants() on a related manager would ignore the relation filter; "
                "call it on the model's own manager."
            )
        return UnscopedTenantQuerySet(self.model, using=self._db)

    def raw(self, *args: Any, **kwargs: Any) -> Any:
        raise TenantScopingError(
            "raw() cannot be tenant-scoped. Use the ORM, or all_tenants() in a system job."
        )


class TenantOwnedModel(models.Model):
    """Abstract base for every tenant-owned model.

    Subclasses should inherit `TenantOwnedModel.Meta` so `base_manager_name` is kept
    (forward foreign key access is then scoped). The `tenants` system check
    (tenants.E001) fails if a subclass ends up with an unscoped default or base manager.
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
        _validate_foreign_keys([self])
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        _check_objs([self])
        return super().delete(*args, **kwargs)

    def refresh_from_db(self, *args: Any, **kwargs: Any) -> None:
        _check_objs([self])
        super().refresh_from_db(*args, **kwargs)
