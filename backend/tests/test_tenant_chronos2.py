"""S3-04: the per-tenant switch of the Chronos-2 model."""

from __future__ import annotations

from io import StringIO

import pytest
from audit.models import AuditEvent
from django.core.management import call_command
from django.core.management.base import CommandError
from tenants.context import tenant_context
from tenants.forecasters import MODEL_SWITCHES, ModelNotEnabledError, create_forecaster
from tenants.models import Tenant

from engine.forecasting import UnknownModelError, registry

from .harness.world import World

pytestmark = pytest.mark.django_db


def run(tenant: str, switch: str) -> str:
    out = StringIO()
    call_command("set_tenant_chronos2", "--tenant", tenant, switch, stdout=out)
    return out.getvalue()


def events(tenant: Tenant) -> list[AuditEvent]:
    with tenant_context(tenant):
        return list(AuditEvent.objects.filter(event_type="tenant.chronos2_changed").order_by("id"))


def test_the_switch_covers_its_own_tenant_only(world: World) -> None:
    a, b = world.a.tenant, world.b.tenant
    with pytest.raises(ModelNotEnabledError):  # off by default
        create_forecaster(a, "chronos2")
    assert "chronos2: on" in run(a.slug, "--on")
    assert create_forecaster(a, "chronos2").name == "chronos2"  # `a` was read before the change
    with pytest.raises(ModelNotEnabledError):
        create_forecaster(b, "chronos2")
    run(a.slug, "--off")
    with pytest.raises(ModelNotEnabledError):
        create_forecaster(a, "chronos2")
    on, off = events(a)
    assert on.actor_id is None
    assert on.payload["changes"] == {"chronos2_enabled": {"old": False, "new": True}}
    assert off.payload["changes"] == {"chronos2_enabled": {"old": True, "new": False}}
    assert events(b) == []


def test_other_models_need_no_switch(world: World) -> None:
    assert create_forecaster(world.a.tenant, "naive_baseline").name == "naive_baseline"
    with pytest.raises(UnknownModelError):
        create_forecaster(world.a.tenant, "nothing")


def test_every_switch_names_a_real_model() -> None:
    assert set(MODEL_SWITCHES) <= set(registry.names())


def test_refusals_write_nothing(world: World) -> None:
    with pytest.raises(CommandError, match="no_change"):
        run(world.a.tenant.slug, "--off")
    with pytest.raises(CommandError, match="tenant_not_found"):
        run("nobody", "--on")
    Tenant.objects.filter(pk=world.b.tenant.pk).update(is_active=False)
    with pytest.raises(CommandError, match="tenant_inactive"):
        run(world.b.tenant.slug, "--on")
    assert events(world.a.tenant) == events(world.b.tenant) == []
