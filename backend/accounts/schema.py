"""OpenAPI descriptions of the authentication and MFA responses (S2-25). Documentation only.

The views build these bodies by hand (accounts.views.describe_user, token_response and the MFA
views); the serializers below describe them for the schema and are never used to render a
response. tests/test_openapi_schema.py checks real responses against them, so a body that changes
without its description fails a test.
"""

from __future__ import annotations

from typing import Any

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse
from rest_framework import serializers
from tenants.models import Currency

from .models import DenialReason
from .roles import Role

ERROR_REF = {"$ref": "#/components/schemas/Error"}


def error(description: str) -> OpenApiResponse:
    """A response with the project's Error body (see core.openapi.ERROR_SCHEMA)."""
    return OpenApiResponse(response=ERROR_REF, description=description)


def _choice(values: list[str], **kwargs: Any) -> serializers.ChoiceField:
    return serializers.ChoiceField(choices=[(v, v) for v in values], **kwargs)


class TenantSummarySerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField(min_value=1)
    name = serializers.CharField()
    slug = serializers.CharField()
    currency_code = _choice(
        list(Currency.values),
        allow_null=True,
        help_text="ISO 4217 code of every cost and price; null until the tenant has chosen one.",
    )


class CurrentUserSerializer(serializers.Serializer[Any]):
    """The caller, read from the database (never from the token)."""

    id = serializers.IntegerField(min_value=1)
    email = serializers.EmailField()
    locale = _choice(["en", "es"])
    state = _choice(["active", "no_active_tenant"])
    denial_reason = _choice([str(r.value) for r in DenialReason], allow_null=True)
    tenant = TenantSummarySerializer(allow_null=True)
    role = _choice([str(r.value) for r in Role], allow_null=True)
    can_approve_risky = serializers.BooleanField()


class TokenSerializer(serializers.Serializer[Any]):
    """A new access token. The refresh token is set in the HttpOnly cookie `refresh_token`
    (SameSite=Strict, Path=/api/auth/token/), never in the body."""

    token_type = _choice(["Bearer"])
    access_token = serializers.CharField()
    expires_in = serializers.IntegerField(help_text="Seconds until the access token expires.")


class TokenWithUserSerializer(TokenSerializer):
    user = CurrentUserSerializer()


class LogoutResponseSerializer(serializers.Serializer[Any]):
    status = _choice(["logged_out"])


class PasswordResetAcceptedSerializer(serializers.Serializer[Any]):
    status = _choice(["accepted"])


class PasswordResetDoneSerializer(serializers.Serializer[Any]):
    status = _choice(["password_reset"])


class MfaEnrolBeginResponseSerializer(serializers.Serializer[Any]):
    status = _choice(["pending"])
    secret = serializers.CharField(help_text="Base32 TOTP secret, shown once.")
    otpauth_uri = serializers.CharField(help_text="otpauth:// URI for the QR code.")
    issuer = serializers.CharField()
    expires_in = serializers.IntegerField(
        required=False,
        help_text="Replacing an authenticator only: seconds left to confirm the new one.",
    )


class MfaEnrolConfirmResponseSerializer(serializers.Serializer[Any]):
    """MFA is on. With an enrolment challenge the login also completes: the token fields and
    `user` are present and the refresh cookie is set. With an access token they are absent."""

    status = _choice(["enabled"])
    recovery_codes = serializers.ListField(
        child=serializers.CharField(), help_text="Shown once; store them safely."
    )
    token_type = _choice(["Bearer"], required=False)
    access_token = serializers.CharField(required=False)
    expires_in = serializers.IntegerField(required=False)
    user = CurrentUserSerializer(required=False)


class MfaStepUpStateSerializer(serializers.Serializer[Any]):
    fresh = serializers.BooleanField()
    max_age_minutes = serializers.FloatField()


class MfaStatusSerializer(serializers.Serializer[Any]):
    enabled = serializers.BooleanField()
    enrolment_pending = serializers.BooleanField()
    # The body key is `required`; DRF moves declared fields off the class, so the name is safe.
    required = serializers.BooleanField()  # type: ignore[assignment]
    required_reason = _choice(
        ["role_approver", "role_admin", "tenant_setting", "admin_reset"], allow_null=True
    )
    recovery_codes_remaining = serializers.IntegerField(min_value=0)
    step_up = MfaStepUpStateSerializer()


class MfaStepUpResponseSerializer(serializers.Serializer[Any]):
    status = _choice(["verified"])
    max_age_minutes = serializers.FloatField()


class MfaRecoveryCodesSerializer(serializers.Serializer[Any]):
    recovery_codes = serializers.ListField(child=serializers.CharField())


class MfaReplaceConfirmResponseSerializer(serializers.Serializer[Any]):
    status = _choice(["replaced"])
    recovery_codes = serializers.ListField(
        child=serializers.CharField(), help_text="A new set, shown once; the old set is dead."
    )


class MfaEnrolmentLinkSerializer(serializers.Serializer[Any]):
    """The one-time link, shown once. Hand it to the member over a trusted channel."""

    status = _choice(["issued"])
    enrolment_url = serializers.CharField(help_text="The token is in the URL fragment.")
    expires_at = serializers.DateTimeField()


class MfaDisableResponseSerializer(serializers.Serializer[Any]):
    status = _choice(["disabled"])


REFRESH_PARAMETERS = [
    OpenApiParameter(
        "refresh_token",
        str,
        OpenApiParameter.COOKIE,
        required=True,
        description="The HttpOnly refresh cookie set by login (Path=/api/auth/token/). A missing "
        "cookie is a 401 refresh_token_missing.",
    ),
    OpenApiParameter(
        "X-Auth-Refresh",
        {"type": "string", "enum": ["1"]},
        OpenApiParameter.HEADER,
        required=True,
        description="CSRF guard: must be exactly 1. Without it the request is a 403 "
        "refresh_request_forbidden.",
    ),
]
