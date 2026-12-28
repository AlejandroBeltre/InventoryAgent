"""S5-04 (FR-F6, NFR-3): a proposal expires after a set time. Nobody can approve it from then on,
whether or not the job that marks it as expired has run."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from importlib import import_module
from typing import Any

import pytest
from accounts.models import User
from audit.models import AuditEvent
from catalog.models import Supplier
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from policies.models import PolicySettings
from proposals import expiry, services, tasks
from proposals.models import Proposal, State
from proposals.states import ProposalExpired, change_state
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.test_proposal_states import (
    a_proposal,
    an_approver,
    approve_now,
    raw_state,
    record_rejection,
)
from tests.test_proposals import forecast_run, generate, get, make_item, tenant

__all__ = ["tenant"]  # the fixture

MINUTE = timedelta(minutes=1)


def at(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: now)


def at_millisecond(moment: datetime) -> datetime:
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def audited(event: AuditEvent) -> datetime | None:
    """The audit log keeps milliseconds."""
    return parse_datetime(event.payload["expires_at"])


# ---- the time a proposal gets --------------------------------------------------------------------


@pytest.mark.parametrize(("setting", "days"), [(None, 7), (3, 3)])
def test_a_proposal_gets_the_time_of_the_organisation(
    world: World, tenant: Tenant, setting: int | None, days: int
) -> None:
    with tenant_context(tenant):
        PolicySettings.objects.update(proposal_expiry_days=setting)
        proposal = a_proposal(world)
        lasts = proposal.expires_at - proposal.created_at
        assert abs(lasts - timedelta(days=days)) < MINUTE
        # A later change of the setting is for later proposals.
        PolicySettings.objects.update(proposal_expiry_days=90)
        event = AuditEvent.objects.get(event_type="proposal.created")
    (listed,) = get(world, "proposal", ordering="expires_at")
    assert parse_datetime(listed["expires_at"]) == proposal.expires_at
    assert audited(event) == at_millisecond(proposal.expires_at)


def test_the_time_cannot_change(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
        later = proposal.expires_at + timedelta(days=1)
        with pytest.raises(IntegrityError, match="expiry of a proposal cannot"):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("UPDATE proposals_proposal SET expires_at = %s", [later])


def test_a_proposal_that_existed_before_gets_seven_days(world: World, tenant: Tenant) -> None:
    migration = import_module("proposals.migrations.0005_expiry")
    old_apps = MigrationLoader(connection).project_state(("proposals", "0005_expiry")).apps
    with tenant_context(tenant):
        proposal = a_proposal(world, overdue=True)
        later = import_module("proposals.migrations.0006_approval")
        with connection.schema_editor(atomic=False) as editor:
            later.drop_triggers(old_apps, editor)
            migration.drop_trigger(old_apps, editor)
            migration.backfill(old_apps, editor)
        proposal.refresh_from_db()
        assert proposal.expires_at == proposal.created_at + timedelta(days=7)


# ---- approving after it, with a late job ---------------------------------------------------------


def test_an_expired_proposal_cannot_be_approved_when_the_job_is_late(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        proposal = a_proposal(world)
        at(monkeypatch, proposal.expires_at)
        with pytest.raises(ProposalExpired) as refused:
            approve_now(proposal, approver)
        assert refused.value.expires_at == proposal.expires_at
        proposal.refresh_from_db()
        assert (proposal.state, proposal.approved_at) == ("proposed", None)
        assert not AuditEvent.objects.filter(event_type="proposal.approved").exists()
    # The job runs days later.
    at(monkeypatch, proposal.expires_at + timedelta(days=5))
    assert tasks.expire_proposals() == 1
    with tenant_context(tenant):
        proposal.refresh_from_db()
        assert proposal.state == "expired"


def test_it_can_be_approved_until_that_moment(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
        at(monkeypatch, proposal.expires_at - timedelta(microseconds=1))
        approve_now(proposal, world.a.users["approver"])
        at(monkeypatch, proposal.expires_at + MINUTE)
        # An approval in time stays, also when the order is placed later.
        assert tasks.expire_proposals() == 0
        change_state(proposal.pk, State.ORDERED, actor=world.a.users["buyer"])


def test_the_database_refuses_a_late_approval_too(world: World, tenant: Tenant) -> None:
    """Raw SQL, which passes by every check in Python. The time passes during the transaction, so
    its start is not the time to compare with."""
    with tenant_context(tenant):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(services, "expires_at_of_new", lambda now: now)
            proposal = a_proposal(world)
        with pytest.raises(IntegrityError, match="expired proposal cannot be approved"):
            raw_state(proposal, "approved")
        with transaction.atomic():
            raw_state(proposal, "rejected")
            transaction.set_rollback(True)


def test_a_voided_approval_keeps_its_time(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        proposal = a_proposal(world, State.APPROVED)
        at(monkeypatch, proposal.expires_at + MINUTE)
        change_state(proposal.pk, State.PROPOSED, actor=world.a.users["buyer"])
        with pytest.raises(ProposalExpired):
            approve_now(proposal, approver)
        assert expiry.expire_overdue() == 1


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks (PostgreSQL)")
def test_the_time_is_checked_after_the_wait_for_the_row(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approval that starts in time and gets the row after it is refused."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer = member(User.objects.create_user("race@example.com", PASSWORD), tenant, "buyer").user
    approver = an_approver(tenant)
    with tenant_context(tenant):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        proposal = Proposal.objects.get()
    results: list[object] = []

    def approve() -> None:
        try:
            with tenant_context(tenant):
                results.append(approve_now(proposal, approver))
        except BaseException as exc:  # noqa: BLE001 (shown by the assertion below)
            results.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=approve)
    with tenant_context(tenant), transaction.atomic():
        Proposal.objects.select_for_update().get(pk=proposal.pk)
        thread.start()
        thread.join(1)
        assert thread.is_alive()  # it waits for the row
        at(monkeypatch, proposal.expires_at + MINUTE)
    thread.join(20)
    assert [type(result) for result in results] == [ProposalExpired]


# ---- the job -------------------------------------------------------------------------------------


def test_the_job_expires_only_what_is_overdue(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
    at(monkeypatch, proposal.expires_at - MINUTE)
    assert tasks.expire_proposals() == 0
    at(monkeypatch, proposal.expires_at)
    assert tasks.expire_proposals() == 1
    assert tasks.expire_proposals() == 0
    with tenant_context(tenant):
        event = AuditEvent.objects.get(event_type="proposal.expired")
        assert (event.actor_id, event.target_id) == (None, str(proposal.pk))
        assert audited(event) == at_millisecond(proposal.expires_at)


@pytest.mark.parametrize("state", [s for s in State if s is not State.PROPOSED])
def test_the_job_leaves_every_other_state(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, state: State
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world, state)
    at(monkeypatch, proposal.expires_at + MINUTE)
    assert tasks.expire_proposals() == 0


def test_nothing_expires_a_proposal_early(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world)
        for actor in (None, world.a.users["admin"]):
            with pytest.raises(ValueError, match="has not passed"):
                change_state(proposal.pk, State.EXPIRED, actor=actor)


def test_a_decision_that_comes_first_wins(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rejected between the query of the job and its turn."""
    real = change_state
    with tenant_context(tenant):
        proposal = a_proposal(world, overdue=True)

        def after_a_rejection(*args: Any, **kwargs: Any) -> Any:
            record_rejection(proposal, world.a.users["approver"])
            real(proposal.pk, State.REJECTED, actor=world.a.users["approver"])
            return real(*args, **kwargs)

        monkeypatch.setattr("proposals.expiry.change_state", after_a_rejection)
        assert expiry.expire_overdue() == 0
        proposal.refresh_from_db()
        assert proposal.state == "rejected"


def test_the_job_goes_on_after_a_tenant_that_fails(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    with tenant_context(tenant):
        proposal = a_proposal(world, overdue=True)
    broken = Tenant.objects.exclude(pk=tenant.pk).order_by("pk")[0]
    real = tenant_context

    def context(entered: Tenant) -> Any:
        if entered == broken:
            raise RuntimeError("Client's name")
        return real(entered)

    monkeypatch.setattr("proposals.tasks.tenant_context", context)
    with pytest.raises(expiry.ExpiryFailed, match="1 tenants"):
        tasks.expire_proposals()
    assert f"tenant {broken.pk} failed: RuntimeError" in caplog.text
    assert "Client" not in caplog.text
    with tenant_context(tenant):
        proposal.refresh_from_db()
        assert proposal.state == "expired"


def test_the_job_goes_on_after_a_proposal_that_fails(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    with tenant_context(tenant):
        broken = a_proposal(world, overdue=True)
        good = Proposal.objects.create(
            run=broken.run,
            supplier=Supplier.objects.create(name="Second"),
            supplier_name="Second",
            expires_at=broken.expires_at,
            created_by=broken.created_by,
        )

    def fail_once(proposal_id: int, *args: Any, **kwargs: Any) -> Any:
        if proposal_id == broken.pk:
            raise RuntimeError("Client's name")
        return change_state(proposal_id, *args, **kwargs)

    monkeypatch.setattr("proposals.expiry.change_state", fail_once)
    with pytest.raises(expiry.ExpiryFailed):
        tasks.expire_proposals()
    assert f"expiry of proposal {broken.pk} failed: RuntimeError" in caplog.text
    assert "Client" not in caplog.text
    with tenant_context(tenant):
        good.refresh_from_db()
        assert good.state == "expired"


def test_the_job_reaches_every_tenant(world: World, tenant: Tenant) -> None:
    with tenant_context(tenant):
        a_proposal(world, overdue=True)
    with tenant_context(world.b.tenant):
        forecast_run(world.b.users["buyer"])
        make_item("A")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(services, "expires_at_of_new", lambda now: now - MINUTE)
            services.generate(world.b.users["buyer"])
    assert tasks.expire_proposals() == 2
    for one in (tenant, world.b.tenant):
        with tenant_context(one):
            assert AuditEvent.objects.filter(event_type="proposal.expired").count() == 1


def test_a_new_generation_cancels_an_overdue_one(world: World, tenant: Tenant) -> None:
    """Before the job ran. It was replaced as well, and either way it is final."""
    with tenant_context(tenant):
        proposal = a_proposal(world, overdue=True)
        forecast_run(world.a.users["buyer"])
        assert generate(world).status_code == 201
        proposal.refresh_from_db()
        assert proposal.state == "cancelled"
