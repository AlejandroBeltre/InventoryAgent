"""Request validation for the authentication endpoints. Input only; no business logic."""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from .emails import InvalidEmailAddress, clean_email_address

MAX_PASSWORD_LENGTH = 1024  # bounds the work a request can make the hasher do


class CleanEmailField(serializers.CharField):
    """An email, normalised once (NFKC, trim, lower) and shape-checked; never repaired."""

    default_error_messages = {"invalid": _("Enter a valid email address.")}

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_length=512, trim_whitespace=False, **kwargs)

    def to_internal_value(self, data: Any) -> str:
        text = super().to_internal_value(data)
        try:
            return clean_email_address(text)
        except InvalidEmailAddress:
            self.fail("invalid")


def password_field() -> serializers.CharField:
    return serializers.CharField(
        max_length=MAX_PASSWORD_LENGTH, trim_whitespace=False, write_only=True
    )


class LoginSerializer(serializers.Serializer[Any]):
    email = CleanEmailField()
    password = password_field()


class PasswordChangeSerializer(serializers.Serializer[Any]):
    current_password = password_field()
    new_password = password_field()


class PasswordResetRequestSerializer(serializers.Serializer[Any]):
    email = CleanEmailField()


class PasswordResetConfirmSerializer(serializers.Serializer[Any]):
    uid = serializers.CharField(max_length=64)
    token = serializers.CharField(max_length=128)
    new_password = password_field()


class LogoutSerializer(serializers.Serializer[Any]):
    all_devices = serializers.BooleanField(required=False, default=False)


class VerificationCodeField(serializers.CharField):
    """A TOTP code (six digits) or a recovery code. Shape only; nothing is repaired."""

    default_error_messages = {"invalid": _("Enter a valid verification code.")}

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(max_length=32, trim_whitespace=False, **kwargs)

    def to_internal_value(self, data: Any) -> str:
        from .mfa import is_valid_code_shape

        text = super().to_internal_value(data)
        if not is_valid_code_shape(text):
            self.fail("invalid")
        return text


class TotpCodeField(VerificationCodeField):
    """Exactly six digits (enrolment confirmation takes no recovery code)."""

    def to_internal_value(self, data: Any) -> str:
        from .mfa import METHOD_TOTP, classify_code

        text = super().to_internal_value(data)
        if classify_code(text) != METHOD_TOTP:
            self.fail("invalid")
        return text


class MfaVerifySerializer(serializers.Serializer[Any]):
    challenge = serializers.CharField(max_length=4096, trim_whitespace=False)
    code = VerificationCodeField()


class MfaCodeSerializer(serializers.Serializer[Any]):
    code = VerificationCodeField()


class MfaEnrolConfirmSerializer(serializers.Serializer[Any]):
    code = TotpCodeField()


class MfaEnrolBeginSerializer(serializers.Serializer[Any]):
    # Required when the caller is a signed-in session (context password_required); not asked
    # with an enrolment challenge, whose holder just proved the password at login.
    password = serializers.CharField(
        max_length=MAX_PASSWORD_LENGTH, trim_whitespace=False, write_only=True, required=False
    )
    # S2-26: the token of the administrator's one-time link (the URL fragment `token`). Needed
    # when policy requires MFA for the caller.
    enrolment_link = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True, required=False
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if self.context.get("password_required") and "password" not in attrs:
            raise serializers.ValidationError(
                {"password": [_("Your password is required to start this setup.")]}
            )
        return attrs


class PasswordConfirmSerializer(serializers.Serializer[Any]):
    """The caller's own password, asked again before a sensitive action."""

    password = password_field()
