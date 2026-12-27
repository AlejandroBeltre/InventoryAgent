"""S2-34: the currency of a tenant: command, audit, API."""

from __future__ import annotations

from io import StringIO

import pytest
from audit.models import AuditEvent
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from tenants.context import tenant_context
from tenants.models import Currency, Tenant

from .auth_helpers import login
from .harness.world import World

pytestmark = pytest.mark.django_db


def run(*args: str) -> str:
    out = StringIO()
    call_command("set_tenant_currency", *args, stdout=out)
    return out.getvalue()


def events(tenant: Tenant) -> list[AuditEvent]:
    with tenant_context(tenant):
        return list(AuditEvent.objects.filter(event_type="tenant.currency_changed"))


@pytest.mark.parametrize("code", Currency.values)
def test_each_currency_reaches_the_api_of_its_own_tenant_only(world: World, code: str) -> None:
    buyers = (world.a.users["buyer"].email, world.b.users["buyer"].email)
    assert login(buyers[0]).json()["user"]["tenant"]["currency_code"] is None  # never a guess
    run("--tenant", world.a.tenant.slug, "--currency", code)
    assert login(buyers[0]).json()["user"]["tenant"]["currency_code"] == code
    assert login(buyers[1]).json()["user"]["tenant"]["currency_code"] is None
    (event,) = events(world.a.tenant)
    assert event.actor_id is None
    assert event.payload["changes"] == {"currency_code": {"old": None, "new": code}}
    assert events(world.b.tenant) == []


def test_another_currency_needs_replace(world: World) -> None:
    tenant = world.a.tenant
    run("--tenant", tenant.slug, "--currency", "DOP")
    with pytest.raises(CommandError, match="currency_already_set"):
        run("--tenant", tenant.slug, "--currency", "USD")
    with pytest.raises(CommandError, match="no_change"):
        run("--tenant", tenant.slug, "--currency", "DOP", "--replace")
    tenant.refresh_from_db()
    assert tenant.currency_code == "DOP"
    assert len(events(tenant)) == 1
    assert "USD (before: DOP)" in run("--tenant", tenant.slug, "--currency", "USD", "--replace")
    assert len(events(tenant)) == 2


@pytest.mark.parametrize("code", ["dop", "GBP", "", "US$"])
def test_unknown_currencies_are_refused(world: World, code: str) -> None:
    with pytest.raises(CommandError, match="currency_unknown"):
        run("--tenant", world.a.tenant.slug, "--currency", code)
    with pytest.raises(IntegrityError), transaction.atomic():
        Tenant.objects.filter(pk=world.a.tenant.pk).update(currency_code=code)


def test_two_runs_at_once_change_it_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    tenant = world.a.tenant
    stale = Tenant.objects.get(pk=tenant.pk)
    run("--tenant", tenant.slug, "--currency", "DOP")
    monkeypatch.setattr("accounts.services._find_tenant", lambda ref: stale)
    with pytest.raises(CommandError, match="conflict"):
        run("--tenant", tenant.slug, "--currency", "USD")
    tenant.refresh_from_db()
    assert tenant.currency_code == "DOP"
    assert len(events(tenant)) == 1


def test_inactive_and_unknown_tenants_are_refused(world: World) -> None:
    Tenant.objects.filter(pk=world.a.tenant.pk).update(is_active=False)
    with pytest.raises(CommandError, match="tenant_inactive"):
        run("--tenant", world.a.tenant.slug, "--currency", "DOP")
    with pytest.raises(CommandError, match="tenant_not_found"):
        run("--tenant", "nobody", "--currency", "DOP")
