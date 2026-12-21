"""Extension point for the step after the password is verified (MFA, S2-02).

`settings.AUTH_POST_PASSWORD_HOOKS` is a list of dotted paths to callables
`hook(request, user) -> None`. They run after the password check succeeded and BEFORE any
token is issued. A hook that wants to stop the login raises `accounts.errors.AuthApiError`
(for example code `mfa_required`); that propagates as an explicit error response and no
token exists. The list is empty today. S2-02 registers its check here.
"""

from __future__ import annotations

from django.conf import settings
from django.utils.module_loading import import_string
from rest_framework.request import Request

from .models import User


def run_post_password_hooks(request: Request, user: User) -> None:
    for dotted in settings.AUTH_POST_PASSWORD_HOOKS:
        import_string(dotted)(request, user)
