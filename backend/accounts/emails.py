"""One place that normalises and checks email addresses (S1-07 review, S2-01).

`normalize_email_address` is the ONLY normalisation: Unicode NFKC, trim, lower-case,
in that order. Every writer and reader of `User.email` goes through it, so a stored
address and a looked-up address are always compared in the same form.

`clean_email_address` is the stricter check used where an address comes from a person
(login, password reset, user creation). It refuses, with an explicit reason, anything
it would otherwise have to correct: it never repairs an address silently.

Non-ASCII addresses are refused (an internationalised domain such as `münchen.de`
must be sent in its `xn--` form). That keeps the database `lower(email)` check and
Python's `str.lower()` in agreement, which they are not for every Unicode letter.
"""

from __future__ import annotations

import unicodedata

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

MAX_EMAIL_LENGTH = 254


class InvalidEmailAddress(ValueError):
    """The address is not acceptable. `reason` is a stable machine-readable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def normalize_email_address(raw: str) -> str:
    """NFKC, trim, lower-case. Pure string work: no validation."""
    return unicodedata.normalize("NFKC", raw).strip().lower()


def clean_email_address(raw: str) -> str:
    """The normalised address, or InvalidEmailAddress(reason)."""
    if not isinstance(raw, str):
        raise InvalidEmailAddress("not_text")
    email = normalize_email_address(raw)
    if not email:
        raise InvalidEmailAddress("blank")
    if len(email) > MAX_EMAIL_LENGTH:
        raise InvalidEmailAddress("too_long")
    if not email.isascii():
        raise InvalidEmailAddress("non_ascii")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in email):
        raise InvalidEmailAddress("forbidden_character")
    if email.count("@") != 1:
        raise InvalidEmailAddress("shape")
    local, domain = email.split("@")
    if not local or not domain or "." not in domain or domain.startswith(("-", ".")):
        raise InvalidEmailAddress("shape")
    try:
        validate_email(email)
    except ValidationError as exc:
        raise InvalidEmailAddress("shape") from exc
    return email
