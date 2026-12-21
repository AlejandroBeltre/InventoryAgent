"""S2-02: the reusable step-up check, exercised through dummy views (permission and decorator)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from accounts import tokens
from accounts.models import RefreshTokenRecord
from accounts.permissions import TenantRequired
from accounts.step_up import FreshMfa, step_up_permission, step_up_required
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from tenants.api import TenantAPIView

from tests.harness.world import PASSWORD, World
from tests.mfa_helpers import authed, code_for, enable_mfa, mfa_post

pytestmark = pytest.mark.django_db


class ByPermission(TenantAPIView):
    permission_classes = [TenantRequired, FreshMfa]

    def post(self, request: Request) -> Response:
        return Response({"done": True})


class ByDecorator(TenantAPIView):
    @step_up_required()
    def post(self, request: Request) -> Response:
        return Response({"done": True})


class ShortWindow(TenantAPIView):
    @step_up_required(max_age_minutes=1)
    def post(self, request: Request) -> Response:
        return Response({"done": True})


class ShortWindowPermission(TenantAPIView):
    permission_classes = [TenantRequired, step_up_permission(1)]

    def post(self, request: Request) -> Response:
        return Response({"done": True})


VIEWS = [ByPermission, ByDecorator]


def call(view: Any, access: str) -> Any:
    request = APIRequestFactory().post("/x", HTTP_AUTHORIZATION=f"Bearer {access}")
    response = view.as_view()(request)
    response.render()
    return response


def bearer_of(client: Any) -> str:
    return str(client._credentials["HTTP_AUTHORIZATION"].split()[1])


@pytest.mark.parametrize("view", VIEWS)
def test_a_login_that_just_proved_mfa_passes(world: World, view: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    response = call(view, bearer_of(client))
    assert response.status_code == 200 and response.data == {"done": True}


@pytest.mark.parametrize("view", VIEWS)
def test_the_proof_expires_after_the_window_and_step_up_renews_it(
    world: World, clock: Any, view: Any
) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    access = bearer_of(client)
    clock.advance(4 * 60)
    assert call(view, access).status_code == 200  # still inside five minutes
    clock.advance(2 * 60)  # now six minutes after the proof
    refused = call(view, access)
    assert refused.status_code == 403
    assert refused.data == {
        "code": "step_up_required",
        "detail": refused.data["detail"],
        "max_age_minutes": 5,
    }
    assert str(refused.data["detail"])
    assert mfa_post(client, "mfa-step-up", {"code": code_for(secret)}).status_code == 200
    assert call(view, access).status_code == 200


@pytest.mark.parametrize("view", [ShortWindow, ShortWindowPermission])
def test_a_custom_window_is_honoured(world: World, clock: Any, view: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    client, _ = authed(buyer.email, PASSWORD, secret)
    access = bearer_of(client)
    clock.advance(50)
    assert call(view, access).status_code == 200
    clock.advance(20)
    refused = call(view, access)
    assert refused.status_code == 403 and refused.data["max_age_minutes"] == 1


def test_the_default_window_comes_from_the_setting(world: World, clock: Any, settings: Any) -> None:
    settings.MFA_STEP_UP_MAX_AGE_MINUTES = 2
    buyer = world.a.users["buyer"]
    client, _ = authed(buyer.email, PASSWORD, enable_mfa(buyer))
    access = bearer_of(client)
    clock.advance(90)
    assert call(ByDecorator, access).status_code == 200
    clock.advance(60)
    refused = call(ByDecorator, access)
    assert refused.status_code == 403 and refused.data["max_age_minutes"] == 2


@pytest.mark.parametrize("view", VIEWS)
def test_a_user_without_mfa_can_never_satisfy_it(world: World, view: Any) -> None:
    buyer = world.a.users["buyer"]
    pair = tokens.issue_token_pair(buyer, mfa_verified_at=timezone.now())  # a forged stamp
    assert call(view, pair.access).status_code == 403


@pytest.mark.parametrize("view", VIEWS)
def test_disabling_or_losing_the_credential_ends_the_proof(world: World, view: Any) -> None:
    from accounts.models import MfaCredential

    buyer = world.a.users["buyer"]
    client, _ = authed(buyer.email, PASSWORD, enable_mfa(buyer))
    access = bearer_of(client)
    assert call(view, access).status_code == 200
    MfaCredential.objects.filter(user=buyer).delete()
    assert call(view, access).status_code == 403


@pytest.mark.parametrize("view", VIEWS)
def test_another_login_of_the_same_user_is_not_fresh(world: World, clock: Any, view: Any) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    _, _ = authed(buyer.email, PASSWORD, secret)
    other = tokens.issue_token_pair(buyer)  # a login without a second factor
    assert call(view, other.access).status_code == 403


@pytest.mark.parametrize("view", VIEWS)
def test_a_stamp_in_the_future_is_refused(world: World, view: Any) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    pair = tokens.issue_token_pair(buyer, mfa_verified_at=timezone.now() + timedelta(minutes=3))
    assert call(view, pair.access).status_code == 403


@pytest.mark.parametrize("view", VIEWS)
def test_a_revoked_login_is_not_fresh(world: World, view: Any) -> None:
    buyer = world.a.users["buyer"]
    client, _ = authed(buyer.email, PASSWORD, enable_mfa(buyer))
    access = bearer_of(client)
    RefreshTokenRecord.objects.filter(user=buyer).update(revoked_at=timezone.now())
    assert call(view, access).status_code == 401  # the token itself is dead


@pytest.mark.parametrize("view", VIEWS)
def test_no_token_and_a_forced_authentication_fail_closed(world: World, view: Any) -> None:
    anonymous = view.as_view()(APIRequestFactory().post("/x"))
    assert anonymous.status_code in (401, 403)
    from rest_framework.test import force_authenticate

    request = APIRequestFactory().post("/x")
    force_authenticate(request, user=world.a.users["buyer"])  # no token claims at all
    response = view.as_view()(request)
    assert response.status_code in (401, 403)


def test_an_approver_without_mfa_cannot_pass(world: World) -> None:
    approver = world.a.users["approver"]
    assert call(ByPermission, tokens.issue_token_pair(approver).access).status_code == 403


@pytest.mark.parametrize("bad", [0, -1, -0.5, True, False])
def test_a_non_positive_window_is_a_programming_error(bad: Any) -> None:
    with pytest.raises(ValueError, match="positive"):
        step_up_required(bad)
    with pytest.raises(ValueError, match="positive"):
        step_up_permission(bad)


def test_the_decorator_keeps_the_method_name() -> None:
    assert ByDecorator.post.__name__ == "post"
