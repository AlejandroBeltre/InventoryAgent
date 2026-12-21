"""History record services (FR-B2, FR-B4, FR-B5): the single place records are created and changed.

The API (S2-04) and, later, the import engine (S2-05) both go through `create_record` and
`validate_record`, so the model rules (validators, `clean()`, CheckConstraints, uniqueness) are
checked in one place. The default location is applied ONLY here, and only when the caller asks
for it explicitly. Nothing is defaulted or corrected silently.

For bulk loads (S2-05) `bulk_create` is the supported path; it must validate each row with
`validate_record` first. Do not use `bulk_update` on foreign-key columns (S1-05 review) and do
not write the audit event inside a transaction that may roll back after a failed audit write.
"""

from __future__ import annotations

from typing import Any

from catalog.models import Location
from django.db import models
from tenants.context import get_current_tenant
from tenants.models import TenantOwnedModel


class DefaultLocationMissing(Exception):
    """The current tenant has no default Location, so none can be applied."""


class LocationRuleError(ValueError):
    """The location rule (FR-B5) was broken. `code` is a stable machine-readable reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def get_default_location() -> Location:
    """The current tenant's default Location. Needs an active tenant_context."""
    location: Location | None = Location.objects.filter(is_default=True).first()
    if location is None:
        raise DefaultLocationMissing("The tenant has no default location.")
    return location


def resolve_location(location: Location | None, use_default_location: bool) -> Location:
    """The location a record will carry: the one given, or the default if explicitly asked.

    Exactly one of the two must be given. Raises LocationRuleError (`location_conflict` or
    `location_required`) or DefaultLocationMissing; never picks a location by itself.
    """
    if use_default_location:
        if location is not None:
            raise LocationRuleError(
                "location_conflict",
                "Pass either a location or use_default_location, not both.",
            )
        return get_default_location()
    if location is None:
        raise LocationRuleError(
            "location_required",
            "A location is required (or pass use_default_location=True).",
        )
    return location


def validate_record(obj: models.Model) -> None:
    """Run every model rule (validators, clean(), constraints, uniqueness). Raises
    django.core.exceptions.ValidationError. Shared by create, update and the import.

    The tenant is filled from the active tenant context first: Django skips a uniqueness
    constraint that includes a column that is still empty, so without it a duplicate would only
    be found by the database."""
    if isinstance(obj, TenantOwnedModel) and obj.tenant_id is None:
        obj.tenant_id = get_current_tenant().pk
    obj.full_clean(validate_unique=True, validate_constraints=True)


def create_record[M: models.Model](
    model: type[M], *, use_default_location: bool = False, **fields: Any
) -> M:
    """Create a history record, validated.

    A record without a location is refused unless the caller passes
    use_default_location=True, in which case the tenant default is applied. Passing
    both a location and use_default_location is a contradiction and is refused.
    """
    fields["location"] = resolve_location(fields.get("location"), use_default_location)
    obj = model(**fields)
    validate_record(obj)
    obj.save()
    return obj
