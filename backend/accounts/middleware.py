"""Per-user language (FR-G5): activate the signed-in user's locale for the request.

Runs after LocaleMiddleware (Accept-Language) so a stored preference wins. With JWT the
Django `request.user` is anonymous, so API requests are localised by Accept-Language; the
auth views localise emails and their own messages from the user's stored locale.
"""

from __future__ import annotations

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.utils import translation


class UserLocaleMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            locale = getattr(user, "locale", "")
            if locale in dict(settings.LANGUAGES):
                translation.activate(locale)
                request.LANGUAGE_CODE = locale
        return self.get_response(request)
