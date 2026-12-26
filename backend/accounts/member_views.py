"""Administrator actions on a member's MFA (S2-26).

* POST members/<membership id>/mfa/enrolment-link/: a one-time link for a member without MFA.
* POST members/<membership id>/mfa/reset/: remove a member's MFA, end their sessions, return
  a new link.

Both can hand control of an approver's second factor to someone else, so the administrator
proves who they are again: a fresh MFA proof when they have MFA, and always their password. That
happens BEFORE the member is looked up, so a refusal says nothing about which ids exist, and a
member of another tenant answers exactly like an id that exists nowhere (404). All rules
(administrator of this tenant, not yourself, active member) live in accounts.services.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from tenants.api import TenantAPIView

from . import exceptions, mfa, services
from .enrolment_links import IssuedLink
from .errors import error_response
from .mfa_views import conflict, no_store, password_refused
from .models import User
from .permissions import require
from .roles import Action
from .schema import MfaEnrolmentLinkSerializer, error
from .serializers import PasswordConfirmSerializer
from .step_up import ensure_step_up

_REFUSALS: dict[type[exceptions.MembershipError], tuple[str, Any, int]] = {
    exceptions.MembershipNotFoundError: (
        "member_not_found",
        _("There is no such member in your organisation."),
        status.HTTP_404_NOT_FOUND,
    ),
    exceptions.SelfChangeError: (
        "self_change_refused",
        _("You cannot do this to your own account. Ask another administrator."),
        status.HTTP_403_FORBIDDEN,
    ),
    exceptions.MemberInactiveError: (
        "member_inactive",
        _("This member is not active."),
        status.HTTP_409_CONFLICT,
    ),
    exceptions.MembershipConflictError: (
        "conflict",
        _("Another change was made at the same time. Nothing was saved; try again."),
        status.HTTP_409_CONFLICT,
    ),
    exceptions.ActorNotAdminError: (  # demoted since the permission check
        "permission_denied",
        _("You do not have permission to perform this action."),
        status.HTTP_403_FORBIDDEN,
    ),
}


class _MemberMfaView(TenantAPIView):
    permission_classes = [require(Action.MANAGE_USERS)]

    def run(
        self, request: Request, membership_id: int, action: Callable[..., IssuedLink]
    ) -> Response:
        admin = request.user
        assert isinstance(admin, User)  # noqa: S101
        data = PasswordConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if mfa.is_enabled(admin):
            ensure_step_up(request)
        refused = password_refused(
            request, admin, data.validated_data["password"], "mfa.admin_action_refused"
        )
        if refused is not None:
            return refused
        try:
            link = action(actor=admin, membership_id=membership_id)
        except (mfa.MfaAlreadyEnabled, mfa.MfaNotEnabled) as exc:
            return conflict(exc)
        except tuple(_REFUSALS) as exc:
            code, detail, status_code = next(
                answer for kind, answer in _REFUSALS.items() if isinstance(exc, kind)
            )
            return error_response(code, detail, status_code)
        return no_store(
            Response(
                {
                    "status": "issued",
                    "enrolment_url": link.url,
                    "expires_at": link.expires_at.isoformat(),
                }
            )
        )


_COMMON = {
    200: MfaEnrolmentLinkSerializer,
    400: error("invalid_request or current_password_incorrect."),
    403: error("permission_denied, step_up_required, self_change_refused or no_active_tenant."),
    404: error("member_not_found."),
    429: error("account_locked."),
}


class MemberMfaLinkView(_MemberMfaView):
    """Issue a one-time MFA enrolment link for a member who has no MFA. It replaces any earlier
    link. Returned once; only its hash is stored."""

    @extend_schema(
        request=PasswordConfirmSerializer,
        responses={
            **_COMMON,
            409: error("mfa_already_enabled, member_inactive or conflict."),
        },
    )
    def post(self, request: Request, membership_id: int) -> Response:
        return self.run(request, membership_id, services.issue_mfa_enrolment_link)


class MemberMfaResetView(_MemberMfaView):
    """Remove a member's authenticator and recovery codes, end their sessions, and return the
    one-time link they need to enrol again."""

    @extend_schema(
        request=PasswordConfirmSerializer,
        responses={**_COMMON, 409: error("mfa_not_enabled, member_inactive or conflict.")},
    )
    def post(self, request: Request, membership_id: int) -> Response:
        return self.run(request, membership_id, services.reset_member_mfa)
