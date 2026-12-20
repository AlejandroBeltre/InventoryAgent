"""Location defaulting for history records (FR-B5). Always explicit, never silent."""

from __future__ import annotations

from typing import Any

from catalog.models import Location
from django.db import models


class DefaultLocationMissing(Exception):
    """The current tenant has no default Location, so none can be applied."""


def get_default_location() -> Location:
    """The current tenant's default Location. Needs an active tenant_context."""
    location: Location | None = Location.objects.filter(is_default=True).first()
    if location is None:
        raise DefaultLocationMissing("The tenant has no default location.")
    return location


def create_record[M: models.Model](
    model: type[M], *, use_default_location: bool = False, **fields: Any
) -> M:
    """Create a history record, validated.

    A record without a location is refused unless the caller passes
    use_default_location=True, in which case the tenant default is applied. Passing
    both a location and use_default_location is a contradiction and is refused.
    """
    if use_default_location:
        if fields.get("location") is not None:
            raise ValueError("Pass either a location or use_default_location, not both.")
        fields["location"] = get_default_location()
    elif fields.get("location") is None:
        raise ValueError("A location is required (or pass use_default_location=True).")
    obj = model(**fields)
    obj.full_clean(validate_unique=True, validate_constraints=True)
    obj.save()
    return obj
