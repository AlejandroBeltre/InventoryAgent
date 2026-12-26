"""S2-30: GET /api/members/, the read-only member list for administrators.

The generic cross-tenant scenarios also run on this route (tests/harness/endpoints.py).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from accounts import mfa
from accounts._write_guard import service_writes
from accounts.models import Membership, MfaCredential, MfaEnrolmentLink, User
from accounts.roles import Role
from audit.models import AuditEvent
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from tenants.context import tenant_context

from tests.harness.endpoints import REGISTRY
from tests.harness.registry import Endpoint
from tests.harness.scenarios import run_member_scenarios
from tests.harness.world import PASSWORD, Side, World
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa, link_token
from tests.test_openapi_schema import properties

pytestmark = pytest.mark.django_db
URL = "/api/members/"
FIELDS = {
    "id",
    "email",
    "role",
    "is_active",
    "is_self",
    "two_step",
    "two_step_required",
    "link_expires_at",
}


def _admin(world: World) -> APIClient:
    return World.client_for(world.a.users["admin"])


def _rows(client: APIClient, **params: str) -> list[dict[str, Any]]:
    response = client.get(URL, params)
    assert response.status_code == 200, response.json()
    rows: list[dict[str, Any]] = response.json()["results"]
    return rows


def _emails(client: APIClient, **params: str) -> list[str]:
    return [r["email"] for r in _rows(client, **params)]


def _by_email(client: APIClient) -> dict[str, dict[str, Any]]:
    return {r["email"]: r for r in _rows(client)}


def _new(side: Side, name: str, role: str = "buyer", **kw: Any) -> User:
    user = User.objects.create_user(f"{name}@example.com", PASSWORD)
    member(user, side.tenant, role, **kw)
    return user


def test_the_list_shows_every_member_of_the_tenant_and_only_the_documented_fields(
    world: World,
) -> None:
    response = _admin(world).get(URL)
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    rows = response.json()["results"]
    expected = {u.email for u in world.a.users.values()} | {world.inactive_member.email}
    assert {r["email"] for r in rows} == expected
    assert response.json()["count"] == len(expected)
    assert all(set(r) == FIELDS for r in rows)
    assert properties("Member") == FIELDS
    assert set(response.json()) == properties("PaginatedMemberList")
    assert [r["email"] for r in rows if r["is_self"]] == [world.a.users["admin"].email]
    with tenant_context(world.a.tenant):
        ids = dict(Membership.objects.values_list("user__email", "pk"))
    assert {r["email"]: r["id"] for r in rows} == ids


@pytest.mark.parametrize("role", ["buyer", "approver", "viewer"])
@pytest.mark.parametrize("method", ["get", "head", "options", "post"])
def test_only_an_administrator_may_call_it(world: World, role: str, method: str) -> None:
    response = getattr(World.client_for(world.a.users[role]), method)(URL)
    assert response.status_code == 403
    assert world.a.users["admin"].email not in response.content.decode()


def test_anonymous_and_tenantless_callers_are_refused(world: World) -> None:
    assert APIClient().get(URL).status_code == 401
    for user in (world.no_membership, world.superuser, world.inactive_member):
        assert World.client_for(user).get(URL).status_code == 403


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_it_is_read_only(world: World, method: str) -> None:
    assert getattr(_admin(world), method)(URL, {}, format="json").status_code == 405


def test_reading_writes_nothing(world: World) -> None:
    client = _admin(world)
    with tenant_context(world.a.tenant):
        before = AuditEvent.objects.count()
    with CaptureQueriesContext(connection) as queries:
        _rows(client)
    writes = ("INSERT", "UPDATE", "DELETE")
    assert not [q["sql"] for q in queries if q["sql"].lstrip().startswith(writes)]
    with tenant_context(world.a.tenant):
        assert AuditEvent.objects.count() == before


# ---- two-step state ------------------------------------------------------------------------------


def test_two_step_state(world: World) -> None:
    enable_mfa(world.a.users["approver"])
    enable_mfa(world.a.users["buyer"], confirmed=False)
    rows = _by_email(_admin(world))
    state = {r: rows[u.email]["two_step"] for r, u in world.a.users.items()}
    assert state == {"admin": "off", "approver": "on", "buyer": "pending", "viewer": "off"}
    required = {r: rows[u.email]["two_step_required"] for r, u in world.a.users.items()}
    assert required == {"admin": True, "approver": True, "buyer": False, "viewer": False}


@pytest.mark.parametrize("for_all", [False, True])
def test_required_agrees_with_the_login_policy(world: World, for_all: bool) -> None:
    """The list writes the policy as SQL; accounts.mfa.policy_for is what login enforces."""
    tenant = world.a.tenant
    tenant.require_mfa_for_all = for_all
    tenant.save(update_fields=["require_mfa_for_all"])
    for role in ("admin", "approver", "buyer", "viewer"):
        for reset in (False, True):
            for user_on in (False, True):
                for member_on in (False, True):
                    name = f"p-{role}-{reset}-{user_on}-{member_on}".lower()
                    user = _new(world.a, name, role, is_active=member_on)
                    User.objects.filter(pk=user.pk).update(
                        mfa_reset_pending=reset, is_active=user_on
                    )
    rows = _rows(_admin(world), page_size="100")
    assert len(rows) == 32 + 5
    for row in rows:
        user = User.objects.get(email=row["email"])
        assert row["two_step_required"] is mfa.policy_for(user).required, row
        assert row["is_active"] is (user.get_active_membership() is not None), row


def _expiry(row: dict[str, Any]) -> datetime | None:
    raw = row["link_expires_at"]
    return None if raw is None else datetime.fromisoformat(raw)


def test_a_live_link_shows_its_expiry_and_never_the_link(world: World) -> None:
    approver = world.a.users["approver"]
    client = _admin(world)
    assert _by_email(client)[approver.email]["link_expires_at"] is None
    token = link_token(approver)
    with tenant_context(world.a.tenant):
        link = MfaEnrolmentLink.objects.get(user=approver)
    response = client.get(URL)
    rows = _by_email(client)
    assert _expiry(rows.pop(approver.email)) == link.expires_at
    assert [r["link_expires_at"] for r in rows.values()] == [None] * len(rows)
    assert token not in response.content.decode()
    assert link.token_hash not in response.content.decode()


@pytest.mark.parametrize("ended", ["used_at", "revoked_at", "expires_at"])
def test_an_ended_link_is_not_shown(world: World, ended: str) -> None:
    approver = world.a.users["approver"]
    link_token(approver)
    with tenant_context(world.a.tenant):
        past = timezone.now() - timedelta(seconds=1)
        MfaEnrolmentLink.objects.filter(user=approver).update(**{ended: past})
    assert _by_email(_admin(world))[approver.email]["link_expires_at"] is None


def test_a_link_of_a_deactivated_member_is_not_shown(world: World) -> None:
    """It cannot be used while the member is inactive."""
    approver = world.a.users["approver"]
    link_token(approver)
    with service_writes(), tenant_context(world.a.tenant):
        Membership.objects.filter(user=approver).update(is_active=False)
    row = _by_email(_admin(world))[approver.email]
    assert row["is_active"] is False and row["link_expires_at"] is None


def test_an_old_link_beside_a_live_one_gives_one_row_with_the_live_expiry(world: World) -> None:
    approver = world.a.users["approver"]
    link_token(approver)
    link_token(approver)
    rows = [r for r in _rows(_admin(world)) if r["email"] == approver.email]
    with tenant_context(world.a.tenant):
        live = MfaEnrolmentLink.objects.live(timezone.now()).get(user=approver)
    assert [_expiry(r) for r in rows] == [live.expires_at]


def test_a_link_issued_by_a_previous_tenant_is_not_shown(world: World) -> None:
    user = world.a.users["approver"]
    link_token(user)
    with service_writes(), tenant_context(world.a.tenant):
        Membership.objects.filter(user=user).delete()
    member(user, world.b.tenant, "approver")
    rows = _by_email(World.client_for(world.b.users["admin"]))
    assert rows[user.email]["link_expires_at"] is None


# ---- search, filters, order, pages ---------------------------------------------------------------


def test_search_by_email(world: World) -> None:
    assert _emails(_admin(world), search="BUYER-a") == [world.a.users["buyer"].email]
    assert _emails(_admin(world), search="buyer-b") == []


def test_filters(world: World) -> None:
    users = world.a.users
    enable_mfa(users["admin"])
    enable_mfa(users["buyer"], confirmed=False)
    client = _admin(world)
    assert _emails(client, role="viewer") == [users["viewer"].email]
    assert _emails(client, is_active="false") == [world.inactive_member.email]
    assert _emails(client, two_step="on") == [users["admin"].email]
    assert _emails(client, two_step="pending") == [users["buyer"].email]
    # The inactive administrator has no two-step verification either, but nobody has to act on it.
    assert _emails(client, two_step_missing="true") == [users["approver"].email]
    off = _emails(client, two_step="off", is_active="true")
    assert off == [users["approver"].email, users["viewer"].email]


def test_a_required_setup_in_progress_still_counts_as_missing(world: World) -> None:
    enable_mfa(world.a.users["approver"], confirmed=False)
    assert world.a.users["approver"].email in _emails(_admin(world), two_step_missing="true")


def test_two_step_order_puts_what_needs_action_first(world: World) -> None:
    users = world.a.users
    enable_mfa(users["admin"])
    enable_mfa(users["buyer"], confirmed=False)
    order = [users["approver"], users["buyer"], users["viewer"], users["admin"]]
    expected = [u.email for u in order] + [world.inactive_member.email]
    assert _emails(_admin(world), ordering="two_step") == expected
    assert _emails(_admin(world), ordering="-two_step") == expected[::-1]


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"two_step": "maybe"}, "invalid_filter"),
        ({"two_step_missing": "yes"}, "invalid_filter"),
        ({"role": "owner"}, "invalid_filter"),
        ({"ordering": "user__password"}, "invalid_ordering"),
        ({"page_size": "101"}, "invalid_page_size"),
        ({"user__password": "x"}, "unknown_parameter"),
    ],
)
def test_bad_parameters_are_refused(world: World, params: dict[str, str], code: str) -> None:
    response = _admin(world).get(reverse("members:member-list"), params)
    assert response.status_code == 400 and response.json()["code"] == code


def test_the_number_of_queries_does_not_grow_with_the_members(world: World) -> None:
    client = _admin(world)
    with CaptureQueriesContext(connection) as few:
        _rows(client, page_size="100")
    for i in range(20):
        user = _new(world.a, f"many-{i}", "approver")
        link_token(user) if i % 2 else enable_mfa(user)
    with CaptureQueriesContext(connection) as many:
        assert len(_rows(client, page_size="100")) == 25
    assert len(many) == len(few)


def test_another_tenants_mfa_and_links_do_not_change_the_list(world: World) -> None:
    client = _admin(world)
    before = _rows(client)
    link_token(world.b.users["approver"])
    enable_mfa(world.b.users["buyer"])
    assert MfaCredential.objects.count() == 1
    assert _rows(client) == before


# ---- the harness option this route uses ----------------------------------------------------------


def _registered(name: str) -> Endpoint:
    return next(e for e in REGISTRY.endpoints if e.url_name == name)


def test_the_harness_fails_when_a_role_outside_reader_roles_can_read(world: World) -> None:
    """Declaring admin-only on a list every role can read must not pass quietly."""
    open_list = replace(_registered("catalog:item-list"), reader_roles=frozenset({Role.ADMIN}))
    with pytest.raises(AssertionError, match="not in reader_roles, so GET must be 403"):
        run_member_scenarios(open_list, world, world.a, world.b)


def test_reader_roles_must_include_admin_and_fit_a_list() -> None:
    with pytest.raises(ValueError, match="must include admin"):
        replace(_registered("members:member-list"), reader_roles=frozenset({Role.BUYER}))
    with pytest.raises(ValueError, match="list routes only"):
        replace(_registered("catalog:item-detail"), reader_roles=frozenset({Role.ADMIN}))
