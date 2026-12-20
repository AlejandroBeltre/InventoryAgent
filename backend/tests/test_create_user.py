"""S2-01: the create_user management command (no membership, platform audit event)."""

from __future__ import annotations

import io
from typing import Any

import pytest
from accounts.models import User
from accounts.user_services import (
    DuplicateUserError,
    InvalidEmailError,
    WeakPasswordError,
    create_user_account,
)
from django.core.management import CommandError, call_command

from tests.auth_helpers import platform_events

pytestmark = pytest.mark.django_db

GOOD = "Tr0ub4dor&3-horse-staple"  # noqa: S105 - test value


def run(*args: str, stdin: str | None = None, monkeypatch: pytest.MonkeyPatch) -> str:
    out = io.StringIO()
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    call_command("create_user", *args, stdout=out)
    return out.getvalue()


def test_creates_a_user_with_no_membership_and_a_platform_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = run(
        "  New.User@Example.COM ", "--password-stdin", stdin=GOOD + "\n", monkeypatch=monkeypatch
    )
    user = User.objects.get(email="new.user@example.com")
    assert user.check_password(GOOD) and user.is_active and not user.is_staff
    assert user.get_active_membership() is None
    assert user.get_tenant_denial_reason() is not None
    assert output.strip() == f"Created user id={user.pk} with no membership."
    assert GOOD not in output
    events = platform_events("user.created")
    assert len(events) == 1
    assert events[0].payload == {"user_id": user.pk}
    assert events[0].target_id == str(user.pk) and events[0].actor_id is None


def test_the_password_is_never_an_argument_or_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PASSWORD", GOOD)
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", GOOD)
    with pytest.raises(CommandError):  # there is no --password option
        call_command("create_user", "a@example.com", "--password", GOOD)
    with pytest.raises(CommandError):  # a second positional would be a password on argv
        call_command("create_user", "a@example.com", GOOD)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "")
    with pytest.raises(CommandError):  # env is ignored: the empty prompt answer is rejected
        call_command("create_user", "a@example.com")
    assert not User.objects.filter(email="a@example.com").exists()


def test_interactive_prompt_asks_twice_and_refuses_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = iter([GOOD, GOOD + "x"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    with pytest.raises(CommandError, match="do not match"):
        call_command("create_user", "b@example.com")
    answers = iter([GOOD, GOOD])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    call_command("create_user", "b@example.com", stdout=io.StringIO())
    assert User.objects.get(email="b@example.com").check_password(GOOD)


def test_duplicate_is_refused_loudly_without_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    run("dup@example.com", "--password-stdin", stdin=GOOD, monkeypatch=monkeypatch)
    with pytest.raises(CommandError, match="already exists") as info:
        run("DUP@example.com", "--password-stdin", stdin=GOOD, monkeypatch=monkeypatch)
    assert GOOD not in str(info.value)
    assert User.objects.filter(email="dup@example.com").count() == 1
    assert len(platform_events("user.created")) == 1  # the refused attempt wrote nothing


@pytest.mark.parametrize("password", ["abc12XY", "password1234", "12345678901234", ""])
def test_weak_passwords_are_refused_by_the_project_validators(
    password: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(CommandError, match="Password rejected") as info:
        run("weak@example.com", "--password-stdin", stdin=password, monkeypatch=monkeypatch)
    assert password not in str(info.value) or password == ""
    assert not User.objects.filter(email="weak@example.com").exists()
    assert platform_events("user.created") == []


@pytest.mark.parametrize("email", ["", "nope", "a@b", "é@x.com", "a b@x.com"])
def test_invalid_email_is_refused(email: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CommandError, match="not acceptable"):
        run(email, "--password-stdin", stdin=GOOD, monkeypatch=monkeypatch)
    assert not User.objects.exclude(email__startswith="operator").exists()


def test_service_is_atomic_when_the_event_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import accounts.user_services as services

    def boom(**kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(services, "record_platform_event", boom)
    with pytest.raises(RuntimeError):
        create_user_account(email="atomic@example.com", password=GOOD)
    assert not User.objects.filter(email="atomic@example.com").exists()


def test_service_errors_are_typed() -> None:
    create_user_account(email="t@example.com", password=GOOD)
    with pytest.raises(DuplicateUserError):
        create_user_account(email="t@example.com", password=GOOD)
    with pytest.raises(WeakPasswordError) as weak:
        create_user_account(email="u@example.com", password="abc")  # noqa: S106
    assert weak.value.messages
    with pytest.raises(InvalidEmailError) as bad:
        create_user_account(email="nope", password=GOOD)
    assert bad.value.reason == "shape"


def test_a_created_user_can_log_in_but_reaches_no_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.auth_helpers import login

    run("fresh@example.com", "--password-stdin", stdin=GOOD, monkeypatch=monkeypatch)
    response = login("fresh@example.com", GOOD)
    assert response.status_code == 200
    assert response.json()["user"]["state"] == "no_active_tenant"
