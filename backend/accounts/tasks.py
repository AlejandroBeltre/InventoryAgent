"""Celery tasks of accounts (S2-27).

* `send_password_reset_email`: the reset email leaves the request (S2-01 review F5). The view
  does the same synchronous work for a known and an unknown email (one audit event, one
  enqueue; the unknown case enqueues `user_id=None`), so the response time does not depend on
  whether the account exists, and the mail server's latency is never in the request.
* `flush_login_failures`: summarises ended failed-login windows into audit events
  (accounts.login_failures). Scheduling it (Celery beat or a cron service) is an infra item.

Every task ends in an explicit status (the return value), or raises: a failed send is audited
and logged, then raised again as `ResetEmailFailed` so Celery records the task as FAILED
(rule 3). The original exception is NOT chained: its message (an SMTP error can contain the
address) would otherwise reach the worker's log through Celery's own failure logging. No retry is
configured (an option for the owner, see the PR). The email backend comes from settings only
(console in development, locmem in tests; the provider is not chosen yet).
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import transaction
from django.utils import translation
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.translation import gettext

from . import login_failures
from .audit_events import emit
from .models import User

logger = logging.getLogger(__name__)

SENT = "sent"
NO_ACCOUNT = "no_account"
ACCOUNT_UNAVAILABLE = "account_unavailable"


class ResetEmailFailed(RuntimeError):
    """The reset email could not be sent. Carries only the class name of the cause."""


def reset_url(user: User) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    url: str = settings.PASSWORD_RESET_URL_TEMPLATE.format(uid=uid, token=token)
    return url


def compose_and_send(user: User) -> None:
    """Send through Django's configured EMAIL_BACKEND, in the user's language."""
    minutes = int(settings.PASSWORD_RESET_TIMEOUT) // 60
    with translation.override(user.locale):
        subject = gettext("Reset your password")
        body = gettext(
            "We received a request to reset your password. Open this link to choose a new "
            "one: %(url)s\n\nThe link works once and expires in %(minutes)d minutes. If you "
            "did not ask for this, you can ignore this message."
        ) % {"url": reset_url(user), "minutes": minutes}
    send_mail(subject, body, None, [user.email], fail_silently=False)


@shared_task(name="accounts.send_password_reset_email")
def send_password_reset_email(user_id: int | None) -> str:
    """Send the reset link to an active account. `None` (unknown email) does nothing."""
    if user_id is None:
        return NO_ACCOUNT
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:  # deactivated between the request and now: no link for it
        logger.info("password reset email not sent: account no longer active")
        return ACCOUNT_UNAVAILABLE
    try:
        compose_and_send(user)
    except Exception as exc:
        # Class name only: SMTP messages can contain the address.
        logger.error("password reset email failed: %s", type(exc).__name__)
        with transaction.atomic():
            emit("auth.password_reset_email_failed", user=user)
        raise ResetEmailFailed(type(exc).__name__) from None
    return SENT


@shared_task(name="accounts.flush_login_failures")
def flush_login_failures() -> int:
    """Summarise every ended failed-login window. Returns how many events were written."""
    return login_failures.flush_all()
