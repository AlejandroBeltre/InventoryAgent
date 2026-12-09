class TenantError(Exception):
    """Base class for tenant scoping failures. Never caught and ignored."""


class TenantContextMissing(TenantError):
    """A tenant-owned model was used while no tenant is set in the context."""


class TenantMismatch(TenantError):
    """An object or write targets a tenant other than the current one."""


class TenantScopingError(TenantError):
    """An operation that cannot be tenant-scoped safely was attempted."""
