"""S2-16 (gate G2 of the S1-12 review): two real PostgreSQL connections race the last-admin guard.

Each iteration builds a fresh tenant (so the append-only audit table needs no clean-up and
the iterations stay cheap), then runs two service calls in two threads. Every thread has its
own Django connection (closed in a `finally`), and a Barrier lines the calls up. Each call
passes its own checks in isolation (each admin acts on the other), so only the row locks in
`accounts.services._lock` keep the tenant from ending with no active admin.

After every iteration:
- exactly one call succeeded (the other raised a typed MembershipError from the allowed set),
- the tenant still has at least one active admin,
- the audit table holds exactly one event per successful change and none for the refused one,
- no raw database error leaked (anything that is not a MembershipError fails the test).

Deadlock-safety: the lock order (ORDER BY pk in `_lock`) means a deadlock should never happen,
so MembershipConflictError is counted and the run asserts it never occurred. If the order
broke, PostgreSQL would abort one call with a deadlock and the service would map it to that
error; asserting zero makes such a regression visible instead of letting it pass as "typed".

What decides these races (stated plainly): in a race between two admins acting on each
other, the loser is stopped by the actor re-read in `_lock` (the winner already demoted,
deactivated or removed it), so the loser raises ActorNotAdminError. `_guard_last_admin` and
the admin-set lock do NOT decide any race here: an actor must itself be an active admin, so
the "target is the only active admin" case cannot be reached through the services, and no
scenario can discriminate a weakened guard (e.g. `len(admins) <= 0`); the guard is
defence in depth, covered by the single-connection tests in test_membership_services.py.
The three-admin scenarios are the ones where nothing but the actor re-read stops a stale
actor (the last-admin guard would not fire because a third admin remains), so dropping
the `not mine.is_active` re-check fails them. Races NOT covered (follow-ups):
reactivate_membership, create_membership, set_can_approve_risky and HTTP-level races.

Hang-safety: pytest-timeout is not installed, so the threads are joined with a timeout and the
test fails if any is still alive; Barrier.wait() has a timeout too. No sleeps.

SQLite has no row locks, so the race tests are skipped there (visible reason). A separate
guard test fails when CI is set and the database is not PostgreSQL.
"""

from __future__ import annotations

import os
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from accounts import services
from accounts.exceptions import (
    ActorNotAdminError,
    BootstrapNotAllowedError,
    MembershipError,
    NoChangeError,
)
from accounts.models import Membership, User
from audit.models import AuditEvent
from django.db import connection
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.membership_helpers import member

IS_POSTGRES = connection.vendor == "postgresql"
ITERATIONS = int(os.environ.get("S216_ITERATIONS", "30"))
BARRIER_TIMEOUT = 20.0
JOIN_TIMEOUT = 60.0

requires_postgres = pytest.mark.skipif(
    not IS_POSTGRES,
    reason="S2-16 needs PostgreSQL row locks (SELECT ... FOR UPDATE); SQLite has none. Runs in CI.",
)

# Outcomes over the whole session, printed at the end of each scenario (pytest -s).
OUTCOMES: dict[str, Counter[str]] = {}


def test_ci_runs_the_concurrency_tests_on_postgres() -> None:
    """The race tests are skipped on SQLite; CI must never silently fall back to it."""
    if os.environ.get("CI"):
        assert connection.vendor == "postgresql"


@dataclass(frozen=True)
class Setup:
    tenant: Tenant
    users: list[User]
    memberships: list[Membership]


Call = Callable[[], Any]
Build = Callable[[Setup], tuple[Call, Call]]


@dataclass(frozen=True)
class Scenario:
    name: str
    roles: tuple[str, ...]  # one membership per role, in order
    build: Build
    call_events: tuple[str, str]  # event type each call writes if it succeeds
    loser_errors: tuple[type[MembershipError], ...]
    both_may_win: bool = False  # the calls are compatible: one or two successes are fine


# The only legitimate loser error in an admin-vs-admin race: the winner already demoted,
# deactivated or removed the loser's actor, and `_lock` re-reads the actor. LastAdminError and
# MembershipConflictError are deliberately NOT allowed (a deadlock is a failure).
_LOSERS: tuple[type[MembershipError], ...] = (ActorNotAdminError,)


def _setup(index: int, roles: tuple[str, ...]) -> Setup:
    tenant = Tenant.objects.create(name=f"T{index}", slug=f"t{index}")
    users = [User.objects.create_user(f"u{index}-{i}@example.com", "pw") for i in range(len(roles))]
    memberships = [member(u, tenant, role) for u, role in zip(users, roles, strict=True)]
    return Setup(tenant, users, memberships)


def _scenarios() -> list[Scenario]:
    def mutual_demote(s: Setup) -> tuple[Call, Call]:
        (u1, u2), (m1, m2) = s.users, s.memberships
        return (
            lambda: services.change_role(actor=u1, membership_id=m2.pk, role="approver"),
            lambda: services.change_role(actor=u2, membership_id=m1.pk, role="approver"),
        )

    def mutual_deactivate(s: Setup) -> tuple[Call, Call]:
        (u1, u2), (m1, m2) = s.users, s.memberships
        return (
            lambda: services.deactivate_membership(actor=u1, membership_id=m2.pk),
            lambda: services.deactivate_membership(actor=u2, membership_id=m1.pk),
        )

    def same_target_deactivate(s: Setup) -> tuple[Call, Call]:
        (u1, u2, _u3), (_m1, _m2, m3) = s.users, s.memberships
        return (
            lambda: services.deactivate_membership(actor=u1, membership_id=m3.pk),
            lambda: services.deactivate_membership(actor=u2, membership_id=m3.pk),
        )

    def demote_vs_deactivate(s: Setup) -> tuple[Call, Call]:
        (u1, u2), (m1, m2) = s.users, s.memberships
        return (
            lambda: services.change_role(actor=u1, membership_id=m2.pk, role="approver"),
            lambda: services.deactivate_membership(actor=u2, membership_id=m1.pk),
        )

    def mutual_remove(s: Setup) -> tuple[Call, Call]:
        (u1, u2), (m1, m2) = s.users, s.memberships
        return (
            lambda: services.remove_membership(actor=u1, membership_id=m2.pk),
            lambda: services.remove_membership(actor=u2, membership_id=m1.pk),
        )

    def remove_vs_demote(s: Setup) -> tuple[Call, Call]:
        (u1, u2), (m1, m2) = s.users, s.memberships
        return (
            lambda: services.remove_membership(actor=u1, membership_id=m2.pk),
            lambda: services.change_role(actor=u2, membership_id=m1.pk, role="viewer"),
        )

    def three_mutual_deactivate(s: Setup) -> tuple[Call, Call]:
        (u1, u2, _u3), (m1, m2, _m3) = s.users, s.memberships
        return (
            lambda: services.deactivate_membership(actor=u1, membership_id=m2.pk),
            lambda: services.deactivate_membership(actor=u2, membership_id=m1.pk),
        )

    def three_mutual_remove(s: Setup) -> tuple[Call, Call]:
        (u1, u2, _u3), (m1, m2, _m3) = s.users, s.memberships
        return (
            lambda: services.remove_membership(actor=u1, membership_id=m2.pk),
            lambda: services.remove_membership(actor=u2, membership_id=m1.pk),
        )

    def three_chain(s: Setup) -> tuple[Call, Call]:
        # The actor of call 2 (u3) is not the target of call 1; call 2 targets call 1's actor.
        (u1, _u2, u3), (m1, m2, _m3) = s.users, s.memberships
        return (
            lambda: services.change_role(actor=u1, membership_id=m2.pk, role="approver"),
            lambda: services.deactivate_membership(actor=u3, membership_id=m1.pk),
        )

    adm2 = ("admin", "admin")
    adm3 = ("admin", "admin", "admin")
    demote, deact, remove = (
        "membership.role_changed",
        "membership.deactivated",
        "membership.removed",
    )
    return [
        Scenario("mutual_demote", adm2, mutual_demote, (demote, demote), _LOSERS),
        Scenario("mutual_deactivate", adm2, mutual_deactivate, (deact, deact), _LOSERS),
        Scenario(
            "same_target_deactivate_three_admins",
            adm3,
            same_target_deactivate,
            (deact, deact),
            (NoChangeError,),
        ),
        Scenario("demote_vs_deactivate", adm2, demote_vs_deactivate, (demote, deact), _LOSERS),
        Scenario("mutual_remove", adm2, mutual_remove, (remove, remove), _LOSERS),
        Scenario("remove_vs_demote", adm2, remove_vs_demote, (remove, demote), _LOSERS),
        # Three admins: the last-admin guard cannot fire, only the actor re-read stops a
        # stale actor, so these fail if `_lock` stops re-checking the actor's is_active/role.
        Scenario(
            "three_admins_mutual_deactivate",
            adm3,
            three_mutual_deactivate,
            (deact, deact),
            _LOSERS,
        ),
        Scenario(
            "three_admins_mutual_remove", adm3, three_mutual_remove, (remove, remove), _LOSERS
        ),
        # Actor of call 2 is outside the contested pair: both may succeed (u3 stays admin).
        Scenario(
            "three_admins_chain",
            adm3,
            three_chain,
            (demote, deact),
            _LOSERS,
            both_may_win=True,
        ),
    ]


SCENARIOS = _scenarios()


@dataclass
class Result:
    value: Any = None
    error: BaseException | None = None


def _race(tenant: Tenant, calls: tuple[Call, Call]) -> list[Result]:
    """Run both calls at once, each on its own thread and its own database connection."""
    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    results = [Result(), Result()]

    def run(slot: int) -> None:
        try:
            with tenant_context(tenant):
                barrier.wait()
                try:
                    results[slot].value = calls[slot]()
                except BaseException as exc:  # noqa: BLE001 - recorded and asserted on below
                    results[slot].error = exc
        except threading.BrokenBarrierError as exc:
            results[slot].error = exc
        finally:
            connection.close()  # this thread's own connection

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=JOIN_TIMEOUT)
    hung = [t.name for t in threads if t.is_alive()]
    assert not hung, f"threads still running after {JOIN_TIMEOUT}s (deadlock or hang): {hung}"
    return results


def _audit_types(tenant: Tenant) -> list[str]:
    qs = AuditEvent.objects.all_tenants().filter(tenant_id=tenant.pk).order_by("id")
    return [e.event_type for e in qs]


def _active_admins(tenant: Tenant) -> int:
    with tenant_context(tenant):
        return Membership.objects.filter(role="admin", is_active=True).count()


def _judge(scenario: Scenario, setup: Setup, results: list[Result], outcomes: Counter[str]) -> None:
    where = f"{scenario.name}: {[(r.value, repr(r.error)) for r in results]}"
    for r in results:
        # A raw database error (OperationalError, IntegrityError, deadlock) lands here.
        assert r.error is None or isinstance(r.error, MembershipError), where
    winner_slots = [n for n, r in enumerate(results) if r.error is None]
    loser_slots = [n for n, r in enumerate(results) if r.error is not None]
    allowed = (1, 2) if scenario.both_may_win else (1,)
    assert len(winner_slots) in allowed, where
    for n in loser_slots:
        loser_error = results[n].error
        assert isinstance(loser_error, scenario.loser_errors), where
        outcomes[f"loser:{type(loser_error).__name__}"] += 1
    outcomes[f"wins:{len(winner_slots)}"] += 1
    assert _active_admins(setup.tenant) >= 1, where
    # One event per successful call, of the type THAT call writes; none for refused calls.
    expected = sorted(scenario.call_events[n] for n in winner_slots)
    assert sorted(_audit_types(setup.tenant)) == expected, (
        f"{where}; audit={_audit_types(setup.tenant)}"
    )


@requires_postgres
@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
def test_concurrent_admin_changes_keep_one_active_admin(
    transactional_audit_db: None, scenario: Scenario
) -> None:
    outcomes: Counter[str] = Counter()
    OUTCOMES[scenario.name] = outcomes
    for i in range(ITERATIONS):
        setup = _setup(i, scenario.roles)
        results = _race(setup.tenant, scenario.build(setup))
        _judge(scenario, setup, results, outcomes)
        # Different lock order would show up as a deadlock mapped to the conflict error.
        assert outcomes["loser:MembershipConflictError"] == 0, (
            f"{scenario.name} iteration {i}: deadlock/serialization failure; "
            f"the lock order is broken. outcomes={dict(outcomes)}"
        )
    print(f"S2-16 {scenario.name}: {ITERATIONS} iterations, outcomes={dict(outcomes)}")


@requires_postgres
def test_concurrent_bootstrap_has_exactly_one_winner(transactional_audit_db: None) -> None:
    outcomes: Counter[str] = Counter()
    OUTCOMES["bootstrap"] = outcomes
    for i in range(ITERATIONS):
        setup = _setup(i, ())
        users = [User.objects.create_user(f"boot{i}-{n}@example.com", "pw") for n in range(2)]
        results = _race(
            setup.tenant,
            (
                lambda u=users[0]: services.bootstrap_membership(user=u),  # type: ignore[misc]
                lambda u=users[1]: services.bootstrap_membership(user=u),  # type: ignore[misc]
            ),
        )
        where = f"bootstrap {i}: {[(r.value, repr(r.error)) for r in results]}"
        for r in results:
            assert r.error is None or isinstance(r.error, MembershipError), where
        errors = [r.error for r in results if r.error is not None]
        assert len(errors) == 1, where
        assert isinstance(errors[0], BootstrapNotAllowedError), where
        outcomes[f"loser:{type(errors[0]).__name__}"] += 1
        assert _active_admins(setup.tenant) == 1, where
        assert _audit_types(setup.tenant) == ["membership.bootstrapped"], where
    print(f"S2-16 bootstrap: {ITERATIONS} iterations, outcomes={dict(outcomes)}")
