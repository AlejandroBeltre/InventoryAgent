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
