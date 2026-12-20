"""S2-01: token service edge cases (rotation race, clock, purge)."""

from __future__ import annotations

from typing import Any

import pytest
from accounts import tokens
from accounts.models import RefreshTokenRecord, User

from tests.conftest import Clock

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return User.objects.create_user("tok@example.com", "pw-for-tests-only-1")


def test_losing_the_rotation_race_is_treated_as_reuse(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair = tokens.issue_token_pair(user)
    real = RefreshTokenRecord.objects

    class Loser:
        """Another request rotated the token between our read and our conditional update."""

        def __getattr__(self, name: str) -> Any:
            return getattr(real, name)

        def filter(self, *args: Any, **kwargs: Any) -> Any:
            queryset = real.filter(*args, **kwargs)
            if "rotated_at__isnull" in kwargs:
                real.filter(pk=kwargs["pk"]).update(rotated_at=tokens._now())
            return queryset

    monkeypatch.setattr("accounts.tokens.RefreshTokenRecord.objects", Loser())
    with pytest.raises(tokens.TokenRejected) as info:
        tokens.rotate_refresh(pair.refresh)
    assert info.value.code == "token_reuse_detected" and info.value.newly_revoked >= 1
    monkeypatch.undo()
    assert not RefreshTokenRecord.objects.filter(revoked_at__isnull=True).exists()


def test_rotation_creates_exactly_one_new_live_record(user: User) -> None:
    pair = tokens.issue_token_pair(user)
    _, new = tokens.rotate_refresh(pair.refresh)
    live = RefreshTokenRecord.objects.filter(rotated_at__isnull=True, revoked_at__isnull=True)
    assert live.count() == 1 and live.get().family_id == new.family_id == pair.family_id


def test_access_token_of_a_rotated_record_stays_valid_until_it_expires(user: User) -> None:
    pair = tokens.issue_token_pair(user)
    tokens.rotate_refresh(pair.refresh)
    assert tokens.authenticate_access(pair.access)[0] == user  # rotation is not revocation


def test_tokens_are_not_issued_to_inactive_users() -> None:
    inactive = User.objects.create_user("off2@example.com", "pw-for-tests-only-1", is_active=False)
    with pytest.raises(ValueError):
        tokens.issue_token_pair(inactive)


def test_expired_records_are_purged_on_issue(user: User, clock: Clock) -> None:
    tokens.issue_token_pair(user)
    clock.advance(10 * 24 * 3600)
    tokens.issue_token_pair(user)
    assert RefreshTokenRecord.objects.count() == 1


def test_a_missing_signing_key_fails_loudly(user: User, settings: Any) -> None:
    from django.core.exceptions import ImproperlyConfigured

    settings.JWT_SIGNING_KEY = ""
    with pytest.raises(ImproperlyConfigured):
        tokens.issue_token_pair(user)
