"""S2-20: a refresh of a login that MFA enrolment ended answers `token_revoked`, not reuse.

Reuse detection is not weakened: a token that WAS rotated and is replayed is still
`token_reuse_detected`, whatever the family was later revoked for.
"""

from __future__ import annotations

import pytest
from accounts import tokens
from accounts.models import RefreshTokenRecord
from audit.models import AuditEvent
from tenants.context import tenant_context

from tests.auth_helpers import refresh
from tests.harness.world import PASSWORD, World
from tests.mfa_helpers import code_for, mfa_post


def _enrol(world: World) -> None:
    client = World.client_for(world.a.users["buyer"])
    secret = mfa_post(client, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    assert mfa_post(client, "mfa-enroll-confirm", {"code": code_for(secret)}).status_code == 200


@pytest.mark.django_db
def test_live_token_of_an_enrolment_revoked_family_is_token_revoked(world: World) -> None:
    buyer = world.a.users["buyer"]
    old = tokens.issue_token_pair(buyer)
    _enrol(world)
    response = refresh(old.refresh)
    assert response.status_code == 401
    assert response.json()["code"] == "token_revoked"
    assert response.cookies["refresh_token"].value == ""  # the dead cookie is cleared
    with tenant_context(world.a.tenant):
        assert not AuditEvent.objects.filter(event_type="auth.refresh_reuse_detected").exists()


@pytest.mark.django_db
def test_replaying_a_rotated_token_is_still_reuse_even_after_enrolment(world: World) -> None:
    buyer = world.a.users["buyer"]
    first = tokens.issue_token_pair(buyer)
    rotated = refresh(first.refresh)
    assert rotated.status_code == 200
    _enrol(world)
    replay = refresh(first.refresh)  # the already-rotated token, replayed
    assert replay.status_code == 401
    assert replay.json()["code"] == "token_reuse_detected"
    assert RefreshTokenRecord.objects.filter(
        family_id=first.family_id, revoked_reason="mfa_enrolled"
    ).exists()


@pytest.mark.django_db
def test_a_logout_revoked_token_is_still_reported_as_reuse(world: World) -> None:
    """Only enrolment gets the new code; other revocations keep their existing answer."""
    buyer = world.a.users["buyer"]
    pair = tokens.issue_token_pair(buyer)
    tokens.revoke_family(pair.family_id, "logout")
    assert refresh(pair.refresh).json()["code"] == "token_reuse_detected"
