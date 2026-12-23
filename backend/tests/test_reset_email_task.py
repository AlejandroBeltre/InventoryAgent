"""S2-27 (S2-01 review F5): the password reset email is sent by a Celery task.

The request does the same work for a known and an unknown email: one audit event and one
enqueue. The task ends in an explicit status, or audits, logs and raises.
"""

from __future__ import annotations

from typing import Any

import pytest
from accounts import tasks
from accounts.models import User
from django.core import mail
from rest_framework.test import APIClient

from tests.auth_helpers import platform_events, post
from tests.harness.world import PASSWORD, World

pytestmark = pytest.mark.django_db

ADMIN_A = "admin-a@example.com"
UNKNOWN = "ghost@example.com"


def reset_request(email: str) -> Any:
    return post(APIClient(), "password-reset", {"email": email})


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Capture what the view enqueues instead of running it."""
    seen: list[Any] = []
    monkeypatch.setattr(tasks.send_password_reset_email, "delay", seen.append)
    return seen


def test_the_view_only_enqueues_and_sends_nothing_itself(world: World, queued: list[Any]) -> None:
    assert reset_request(ADMIN_A).status_code == 202
    assert queued == [world.a.users["admin"].pk]
    assert mail.outbox == []  # nothing was sent inside the request


def test_known_unknown_and_inactive_do_the_same_work(world: World, queued: list[Any]) -> None:
    User.objects.create_user("off@example.com", PASSWORD, is_active=False)
    answers = [reset_request(e) for e in (ADMIN_A, UNKNOWN, "off@example.com")]
    assert len({(a.status_code, a.content) for a in answers}) == 1
    assert queued == [world.a.users["admin"].pk, None, None]  # one enqueue each
    assert len(platform_events("auth.password_reset_requested")) == 1
    assert len(platform_events("auth.password_reset_ignored")) == 2


def test_a_broker_failure_is_loud_and_the_same_for_both(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broker_down(*args: Any) -> None:
        raise ConnectionError("broker unreachable")

    monkeypatch.setattr(tasks.send_password_reset_email, "delay", broker_down)
    for email in (ADMIN_A, UNKNOWN):
        with pytest.raises(ConnectionError):
            reset_request(email)


def test_the_task_sends_the_link(world: World) -> None:
    assert tasks.send_password_reset_email(world.a.users["admin"].pk) == tasks.SENT
    assert len(mail.outbox) == 1 and mail.outbox[0].to == [ADMIN_A]
    assert "#uid=" in str(mail.outbox[0].body)


def test_the_task_through_celery_eagerly(world: World) -> None:
    result = tasks.send_password_reset_email.delay(world.a.users["admin"].pk)
    assert result.get() == tasks.SENT and len(mail.outbox) == 1


def test_the_task_statuses_for_no_account_and_an_inactive_one(world: World) -> None:
    assert tasks.send_password_reset_email(None) == tasks.NO_ACCOUNT
    off = User.objects.create_user("off@example.com", PASSWORD, is_active=False)
    assert tasks.send_password_reset_email(off.pk) == tasks.ACCOUNT_UNAVAILABLE
    assert mail.outbox == []


def test_a_send_failure_is_audited_logged_and_raised(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise ConnectionRefusedError(f"cannot reach smtp for {ADMIN_A}")

    monkeypatch.setattr(tasks, "send_mail", broken)
    with pytest.raises(tasks.ResetEmailFailed, match="^ConnectionRefusedError$") as info:
        tasks.send_password_reset_email(world.a.users["admin"].pk)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert len(platform_events("auth.password_reset_email_failed")) == 1
    assert "ConnectionRefusedError" in caplog.text and ADMIN_A not in caplog.text


def test_through_the_api_a_send_failure_does_not_change_the_answer(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise ConnectionRefusedError("smtp down")

    monkeypatch.setattr(tasks, "send_mail", broken)
    response = reset_request(ADMIN_A)  # eager in tests; a real worker is out of the request
    assert response.status_code == 202 and response.json() == {"status": "accepted"}
    assert len(platform_events("auth.password_reset_email_failed")) == 1


def test_celery_failure_logging_never_shows_the_address(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Celery logs a failed task with its exception and traceback; the SMTP message (which can
    hold the address) must not be in it."""

    def broken(*args: Any, **kwargs: Any) -> None:
        raise ConnectionRefusedError(f"cannot reach smtp for {ADMIN_A}")

    monkeypatch.setattr(tasks, "send_mail", broken)
    with caplog.at_level("DEBUG"):
        result = tasks.send_password_reset_email.delay(world.a.users["admin"].pk)
    assert result.failed() and isinstance(result.result, tasks.ResetEmailFailed)
    assert "ConnectionRefusedError" in caplog.text and ADMIN_A not in caplog.text
    assert ADMIN_A not in str(result.traceback)


def test_production_settings_never_run_tasks_in_the_request() -> None:
    import config.settings as real

    assert real.CELERY_TASK_ALWAYS_EAGER is False
