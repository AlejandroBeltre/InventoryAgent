from __future__ import annotations

from tenants.context import tenant_context
from tenants.models import Tenant

from .models import Location

DEFAULT_LOCATION_CODE = "MAIN"
DEFAULT_LOCATION_NAME = "Main"


def ensure_default_location(tenant: Tenant) -> Location:
    """Return the tenant's default Location, creating it if missing. Idempotent.

    Errors propagate; nothing is swallowed. If a non-default row already holds the
    code, the unique constraint fails loudly rather than being renamed silently.
    """
    with tenant_context(tenant):
        existing: Location | None = Location.objects.filter(is_default=True).first()
        if existing is not None:
            return existing
        created: Location = Location.objects.create(
            code=DEFAULT_LOCATION_CODE, name=DEFAULT_LOCATION_NAME, is_default=True
        )
        return created
