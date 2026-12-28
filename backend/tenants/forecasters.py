"""The forecasting models that a tenant may use (S3-04).

Backend code gets its models here and not from the engine's registry, which knows no tenants.
"""

from __future__ import annotations

from engine.forecasting import Forecaster, registry
from engine.forecasting.base import Parameter

from .models import Tenant

# Model name -> the switch on Tenant that allows it. A model that is not here is open to everyone.
MODEL_SWITCHES = {"chronos2": "chronos2_enabled"}


class ModelNotEnabledError(PermissionError):
    """The model is switched off for this tenant. There is no fallback to another one."""


def _switched_on(tenant: Tenant, switch: str) -> bool:
    """Read from the database each time."""
    return Tenant.objects.filter(pk=tenant.pk, **{switch: True}).exists()


def switched_on_models(tenant: Tenant) -> tuple[str, ...]:
    """The models with a switch that this tenant has on."""
    return tuple(name for name, switch in MODEL_SWITCHES.items() if _switched_on(tenant, switch))


def create_forecaster(tenant: Tenant, name: str, **parameters: Parameter) -> Forecaster:
    """A model by name, if the tenant may use it. The switch is read from the database each time."""
    switch = MODEL_SWITCHES.get(name)
    if switch is not None and not _switched_on(tenant, switch):
        raise ModelNotEnabledError(f"model {name!r} is not enabled for tenant {tenant.slug!r}")
    return registry.create(name, **parameters)
