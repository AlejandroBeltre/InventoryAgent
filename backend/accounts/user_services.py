"""Creating a user account (platform operator action, S2-01).

A user created here has NO membership and so no access to any tenant. The first admin of a
tenant is made afterwards by the separate bootstrap command (which needs an existing user).
There is no public signup in the MVP (the SOW assumes manual tenant onboarding).

The password is validated with the project validators, hashed by Django, and never logged
or returned. The event `user.created` is a PLATFORM event (no tenant exists yet) with the
fixed payload {user_id}, written in the same transaction as the user.
"""

from __future__ import annotations

from audit.services import record_platform_event
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from .emails import InvalidEmailAddress, clean_email_address
from .models import User


class UserCreationError(Exception):
    """Base class: the account was not created and nothing was written."""


class InvalidEmailError(UserCreationError):
    """The email address is not acceptable (`reason` is a stable code)."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"The email address is not acceptable ({reason})")
        self.reason = reason


class WeakPasswordError(UserCreationError):
    """The password failed the project password validators (`messages` say why)."""

    def __init__(self, messages: list[str]) -> None:
        super().__init__("The password does not meet the requirements")
        self.messages = messages


class DuplicateUserError(UserCreationError):
    """A user with this email already exists."""


def create_user_account(*, email: str, password: str) -> User:
    try:
        clean = clean_email_address(email)
    except InvalidEmailAddress as exc:
        raise InvalidEmailError(exc.reason) from exc
    try:
        validate_password(password, User(email=clean))
    except ValidationError as exc:
        raise WeakPasswordError(list(exc.messages)) from exc
    with transaction.atomic():
        try:
            with transaction.atomic():  # savepoint: a duplicate must not poison the outer one
                user = User.objects.create_user(clean, password)
        except IntegrityError as exc:
            raise DuplicateUserError("A user with this email already exists") from exc
        record_platform_event(
            event_type="user.created",
            actor=None,
            target=user,
            payload={"user_id": user.pk},
        )
    return user
