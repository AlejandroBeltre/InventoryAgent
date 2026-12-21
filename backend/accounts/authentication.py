"""DRF authentication: `Authorization: Bearer <access token>` (S2-01).

The only authenticator of the API. No session or cookie authentication exists, so there
is nothing for CSRF to attack on these endpoints. A request with no Authorization header
(or another scheme) is anonymous; a Bearer token that is bad is an explicit 401 with a
machine-readable code, never "anonymous".
"""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request

from . import tokens
from .models import MfaChallenge

MESSAGES = {
    "token_expired": _("The access token has expired."),
    "token_invalid": _("The access token is not valid."),
}


class JWTAuthentication(BaseAuthentication):
    def authenticate(self, request: Request) -> tuple[Any, Any] | None:
        header = request.META.get("HTTP_AUTHORIZATION", "")
        parts = header.split()
        if not parts or parts[0].lower() != "bearer":
            return None
        if len(parts) != 2:
            raise AuthenticationFailed(MESSAGES["token_invalid"], code="token_invalid")
        try:
            user, claims = tokens.authenticate_access(parts[1])
        except tokens.TokenRejected as exc:
            code = exc.code if exc.code in MESSAGES else "token_invalid"
            raise AuthenticationFailed(MESSAGES[code], code=code) from exc
        return user, claims

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="api"'


class MfaEnrolAuthentication(JWTAuthentication):
    """For the two enrolment endpoints only: an access token, or an ENROLMENT challenge token.

    The challenge (type `mfa_challenge`, purpose `enroll`) is what a user gets at login when
    policy requires MFA and none is set up; it proves the password only. It is accepted here and
    nowhere else: every other view uses JWTAuthentication, which refuses it by token type.
    """

    def authenticate(self, request: Request) -> tuple[Any, Any] | None:
        from . import mfa  # imported here: accounts.mfa needs DRF views, which need this module

        header = request.META.get("HTTP_AUTHORIZATION", "")
        parts = header.split()
        if not parts or parts[0].lower() != "bearer":
            return None
        if len(parts) != 2:
            raise AuthenticationFailed(MESSAGES["token_invalid"], code="token_invalid")
        try:
            user, claims = tokens.authenticate_access(parts[1])
            return user, claims
        except tokens.TokenRejected as access_failure:
            try:
                challenge_user, record = mfa.resolve_challenge(parts[1], MfaChallenge.ENROLL)
            except mfa.MfaChallengeError:
                code = access_failure.code if access_failure.code in MESSAGES else "token_invalid"
                raise AuthenticationFailed(MESSAGES[code], code=code) from access_failure
            return challenge_user, record  # request.auth is the MfaChallenge record
