"""Authentication endpoints (S2-01): login, token refresh, logout, me, password change and reset.

Authentication is JWT (see accounts.tokens). Every view uses TenantAPIView, so the tenant
context is set from the authenticated user and restored in a finally (option C). The
default permission is TenantRequired (option B); the views below that opt out say so, and
tests pin exactly which ones (tests/test_auth_api.py).

Failure rules:

* every failure is {"code", "detail"} with a stable code (accounts.errors);
* known and unknown emails get the same status, body and work (no enumeration);
* failed attempts are counted BEFORE the password is checked and persist (accounts.throttle);
* a failure writes its audit event inside its own atomic block and then RETURNS a response
  (never raises afterwards), so the event survives the failed request.
"""

from __future__ import annotations

import logging
from typing import Any, cast

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone, translation
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from tenants.api import TenantAPIView

from . import jwt, locking, mfa, throttle, tokens
from .audit_events import emit
from .errors import error_response
from .hooks import run_post_password_hooks
from .models import User
from .schema import (
    REFRESH_PARAMETERS,
    CurrentUserSerializer,
    LogoutResponseSerializer,
    PasswordResetAcceptedSerializer,
    PasswordResetDoneSerializer,
    TokenSerializer,
    TokenWithUserSerializer,
    error,
)
from .serializers import (
    LoginSerializer,
    LogoutSerializer,
    PasswordChangeSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
)
from .step_up import ensure_step_up

logger = logging.getLogger(__name__)

REFRESH_COOKIE_PATH = "/api/auth/token/"


# ---- shared helpers -----------------------------------------------------------


def describe_user(user: User) -> dict[str, Any]:
    """Who the caller is, from the database (never from a token)."""
    membership = user.get_active_membership()
    reason = user.get_tenant_denial_reason()
    return {
        "id": user.pk,
        "email": user.email,
        "locale": user.locale,
        "state": "active" if membership is not None else "no_active_tenant",
        "denial_reason": str(reason.value) if reason is not None else None,
        "tenant": (
            {
                "id": membership.tenant.pk,
                "name": membership.tenant.name,
                "slug": membership.tenant.slug,
            }
            if membership is not None
            else None
        ),
        "role": membership.role if membership is not None else None,
        "can_approve_risky": membership.can_approve_risky if membership is not None else False,
    }


def token_response(pair: tokens.TokenPair, user: User | None = None) -> Response:
    """Access token in the body, refresh token in an HttpOnly cookie scoped to the token path."""
    body: dict[str, Any] = {
        "token_type": "Bearer",
        "access_token": pair.access,
        "expires_in": int((pair.access_expires_at - timezone.now()).total_seconds()),
    }
    if user is not None:
        body["user"] = describe_user(user)
    response = Response(body)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    response.set_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        pair.refresh,
        max_age=max(1, int((pair.refresh_expires_at - timezone.now()).total_seconds())),
        path=REFRESH_COOKIE_PATH,
        secure=settings.AUTH_REFRESH_COOKIE_SECURE,
        httponly=True,
        samesite="Strict",
    )
    return response


def clear_refresh_cookie(response: Response) -> Response:
    response.delete_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        samesite="Strict",
    )
    return response


def rate_limited(verdict: throttle.Verdict) -> Response:
    if verdict.locked:
        return error_response(
            "account_locked",
            _("Too many failed attempts. Try again later."),
            status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(verdict.retry_after)},
            retry_after=verdict.retry_after,
        )
    return error_response(
        "rate_limited",
        _("Too many requests. Try again later."),
        status.HTTP_429_TOO_MANY_REQUESTS,
        headers={"Retry-After": str(verdict.retry_after)},
        retry_after=verdict.retry_after,
    )


def password_problems(password: str, user: User) -> list[dict[str, str]]:
    try:
        validate_password(password, user)
    except DjangoValidationError as exc:
        return [
            {"code": str(e.code), "message": str(e.message % (e.params or {}))}
            for e in exc.error_list
        ]
    return []


def password_invalid(problems: list[dict[str, str]]) -> Response:
    return error_response(
        "password_invalid",
        _("The new password does not meet the requirements."),
        status.HTTP_400_BAD_REQUEST,
        errors=problems,
    )


# ---- login --------------------------------------------------------------------


class LoginView(TenantAPIView):
    """Email and password in; access token (body) and refresh token (cookie) out."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=LoginSerializer,
        responses={
            200: TokenWithUserSerializer,
            400: error("invalid_request."),
            401: error(
                "invalid_credentials; or mfa_required / mfa_enrollment_required with a "
                "`challenge` for the second step (no token is issued)."
            ),
            403: error("origin_not_allowed."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        if not _origin_allowed(request):
            return origin_refused()
        data = LoginSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        email: str = data.validated_data["email"]
        password: str = data.validated_data["password"]
        lockout = int(settings.AUTH_LOCKOUT_SECONDS)

        ip_verdict = throttle.attempt("login_ip", throttle.client_ip(request))
        if not ip_verdict.allowed:
            return rate_limited(ip_verdict)
        account = throttle.attempt("login_account", email, lockout=lockout)
        if not account.allowed:
            if account.just_locked:
                self._record_failure(email, lockout, locked=True)
            return rate_limited(account)

        # Django's backend hashes a dummy password when the user does not exist, and
        # returns None for an inactive user after checking the password: same work either way.
        user = authenticate(request, username=email, password=password)
        if user is None:
            verdict = throttle.register_failure("login_account", email, lockout=lockout)
            self._record_failure(email, lockout, locked=verdict.just_locked)
            if verdict.locked:
                return rate_limited(verdict)
            return error_response(
                "invalid_credentials",
                _("The email or password is not correct."),
                status.HTTP_401_UNAUTHORIZED,
            )

        assert isinstance(user, User)  # noqa: S101 - narrows the type for mypy
        run_post_password_hooks(request, user)  # MFA extension point (S2-02)
        with transaction.atomic():
            pair = tokens.issue_token_pair(user)
            User.objects.filter(pk=user.pk).update(last_login=timezone.now())
            emit("auth.login_succeeded", user=user, actor=user)
        throttle.clear("login_account", email)
        return token_response(pair, user)

    @staticmethod
    def _record_failure(email: str, lockout: int, *, locked: bool) -> None:
        known = User.objects.filter(email=email).first()
        reason = (
            "user_inactive"
            if known is not None and not known.is_active
            else ("invalid_credentials")
        )
        with transaction.atomic():
            emit("auth.login_failed", user=known, payload={"reason": reason})
            if locked:
                emit("auth.account_locked", user=known, payload={"lockout_seconds": lockout})


# ---- refresh ------------------------------------------------------------------


def _origin_allowed(request: Request) -> bool:
    """A browser sends Origin on every cross-origin POST (and on same-origin ones), so a request
    WITH an Origin must come from an allowed origin. A request without one is not from a browser
    page (curl, server-to-server, the mobile app); it carries no ambient cookie authority on
    login or reset, and the refresh endpoint additionally requires a custom header (S2-01
    review F10; the stricter option, rejecting a missing Origin, is listed in the PR)."""
    origin = request.META.get("HTTP_ORIGIN")
    return origin is None or origin in settings.AUTH_ALLOWED_ORIGINS


def origin_refused() -> Response:
    return error_response(
        "origin_not_allowed",
        _("This request is not allowed from this origin."),
        status.HTTP_403_FORBIDDEN,
    )


class TokenRefreshView(TenantAPIView):
    """Exchange the refresh cookie for a new pair (rotation, reuse detection).

    CSRF defence for this cookie-reading endpoint (the cookie is SameSite=Strict as well):
    the request must carry the custom header named in settings (AUTH_REFRESH_HEADER_*; a
    cross-site page cannot add a custom header without a CORS preflight, and none is
    allowed), and an Origin header, when present, must be in AUTH_ALLOWED_ORIGINS.
    """

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=None,
        parameters=REFRESH_PARAMETERS,
        responses={
            200: TokenWithUserSerializer,
            401: error(
                "refresh_token_missing, token_invalid, token_expired, token_revoked, "
                "token_reuse_detected or mfa_required_relogin (the cookie is cleared)."
            ),
            403: error("refresh_request_forbidden (X-Auth-Refresh missing or Origin refused)."),
            429: error("rate_limited."),
        },
    )
    def post(self, request: Request) -> Response:
        if request.META.get(
            settings.AUTH_REFRESH_HEADER_META
        ) != settings.AUTH_REFRESH_HEADER_VALUE or not _origin_allowed(request):
            return error_response(
                "refresh_request_forbidden",
                _("This request is not allowed from this origin."),
                status.HTTP_403_FORBIDDEN,
            )
        verdict = throttle.attempt("refresh_ip", throttle.client_ip(request))
        if not verdict.allowed:
            return rate_limited(verdict)
        cookie = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        if not cookie:
            return error_response(
                "refresh_token_missing",
                _("There is no refresh token."),
                status.HTTP_401_UNAUTHORIZED,
            )
        try:
            user, pair = tokens.rotate_refresh(cookie)
        except tokens.TokenRejected as exc:
            if exc.code == "token_reuse_detected":
                if exc.newly_revoked:  # once per incident, not once per replay
                    with transaction.atomic():
                        emit("auth.refresh_reuse_detected", user=exc.user, actor=None)
                detail = _("This refresh token was already used. Sign in again.")
            elif exc.code == "token_revoked":
                detail = _("This session was ended. Sign in again.")
            elif exc.code == "mfa_required_relogin":
                return error_response(
                    exc.code,
                    _("Two-factor authentication is required. Sign in again."),
                    status.HTTP_401_UNAUTHORIZED,
                )
            elif exc.code == "token_expired":
                detail = _("The refresh token has expired. Sign in again.")
            else:
                detail = _("The refresh token is not valid. Sign in again.")
            return clear_refresh_cookie(
                error_response(exc.code, detail, status.HTTP_401_UNAUTHORIZED)
            )
        return token_response(pair, user)


# ---- logout, me, password change (tenant-optional views) ---------------------------


class LogoutView(TenantAPIView):
    """Revoke this login (its token family), or every login of the user."""

    permission_classes = [IsAuthenticated]  # tenant-optional by design (S1-07 F5)

    @extend_schema(request=LogoutSerializer, responses={200: LogoutResponseSerializer})
    def post(self, request: Request) -> Response:
        data = LogoutSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        everywhere: bool = data.validated_data["all_devices"]
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        with transaction.atomic():
            if everywhere:
                tokens.invalidate_all_tokens(user, "logout_all")
            else:
                family = tokens.family_of_access(cast(jwt.Claims, request.auth).jti)
                if family is not None:
                    tokens.revoke_family(family, "logout")
            emit("auth.logout", user=user, actor=user, payload={"all_devices": everywhere})
        return clear_refresh_cookie(Response({"status": "logged_out"}))


class MeView(TenantAPIView):
    """The caller, with the active tenant, role and locale (or an explicit no-tenant state)."""

    permission_classes = [IsAuthenticated]  # tenant-optional by design (S1-07 F5)

    @extend_schema(responses={200: CurrentUserSerializer})
    def get(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        response = Response(describe_user(user))
        response["Cache-Control"] = "no-store"
        return response


class PasswordChangeView(TenantAPIView):
    permission_classes = [IsAuthenticated]  # tenant-optional by design (S1-07 F5)

    @extend_schema(
        request=PasswordChangeSerializer,
        responses={
            200: TokenSerializer,
            400: error(
                "invalid_request, current_password_incorrect, password_unchanged or "
                "password_invalid (with `errors`)."
            ),
            403: error("step_up_required (users with MFA need a fresh MFA proof)."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        data = PasswordChangeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        # S2-01 review for S2-02: a user with MFA must have proved it recently to change the
        # password (before any password guess is allowed, so a stolen access token is not enough).
        has_mfa = mfa.is_enabled(user)
        if has_mfa:
            ensure_step_up(request)
        lockout = int(settings.AUTH_LOCKOUT_SECONDS)
        identifier = str(user.pk)
        verdict = throttle.attempt("pwchange_account", identifier, lockout=lockout)
        if not verdict.allowed:
            return rate_limited(verdict)
        if not user.check_password(data.validated_data["current_password"]):
            lock = throttle.register_failure("pwchange_account", identifier, lockout=lockout)
            with transaction.atomic():
                emit("auth.password_change_failed", user=user, actor=user)
            if lock.locked:
                return rate_limited(lock)
            return error_response(
                "current_password_incorrect",
                _("The current password is not correct."),
                status.HTTP_400_BAD_REQUEST,
            )
        new_password: str = data.validated_data["new_password"]
        if user.check_password(new_password):
            return error_response(
                "password_unchanged",
                _("The new password must differ from the current one."),
                status.HTTP_400_BAD_REQUEST,
            )
        problems = password_problems(new_password, user)
        if problems:
            return password_invalid(problems)
        with transaction.atomic():
            user.set_password(new_password)
            user.save(update_fields=["password"])
            tokens.invalidate_all_tokens(user, "password_changed")
            # The new login keeps the MFA proof the caller just showed (it was fresh above).
            pair = tokens.issue_token_pair(
                user, mfa_verified_at=timezone.now() if has_mfa else None
            )
            emit("auth.password_changed", user=user, actor=user)
        throttle.clear("pwchange_account", identifier)
        return token_response(pair)


# ---- password reset -----------------------------------------------------------


def _reset_url(user: User) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    url: str = settings.PASSWORD_RESET_URL_TEMPLATE.format(uid=uid, token=token)
    return url


def _send_reset_email(user: User) -> None:
    """Send through Django's configured EMAIL_BACKEND (the provider is the owner's choice)."""
    minutes = int(settings.PASSWORD_RESET_TIMEOUT) // 60
    with translation.override(user.locale):
        subject = gettext("Reset your password")
        body = gettext(
            "We received a request to reset your password. Open this link to choose a new "
            "one: %(url)s\n\nThe link works once and expires in %(minutes)d minutes. If you "
            "did not ask for this, you can ignore this message."
        ) % {"url": _reset_url(user), "minutes": minutes}
    send_mail(subject, body, None, [user.email], fail_silently=False)


class PasswordResetRequestView(TenantAPIView):
    """Always answers 202 with the same body, whether or not the email exists."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=PasswordResetRequestSerializer,
        responses={
            202: PasswordResetAcceptedSerializer,
            400: error("invalid_request."),
            403: error("origin_not_allowed."),
            429: error("rate_limited."),
        },
    )
    def post(self, request: Request) -> Response:
        if not _origin_allowed(request):
            return origin_refused()
        data = PasswordResetRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        email: str = data.validated_data["email"]
        ip_verdict = throttle.attempt("reset_ip", throttle.client_ip(request))
        if not ip_verdict.allowed:
            return rate_limited(ip_verdict)
        account = throttle.attempt("reset_account", email)  # counted whether or not it exists
        if not account.allowed:
            return rate_limited(account)
        user = User.objects.filter(email=email, is_active=True).first()
        if user is None:
            with transaction.atomic():
                emit(
                    "auth.password_reset_ignored",
                    user=None,
                    payload={"reason": "unknown_or_inactive"},
                )
        else:
            with transaction.atomic():
                emit("auth.password_reset_requested", user=user)
            try:
                _send_reset_email(user)
            except Exception as exc:  # noqa: BLE001 - logged and audited; the reply must not differ
                # Same reply for known and unknown emails is a security requirement, so the
                # failure cannot be reported to the caller. It is logged (class name only: SMTP
                # messages can contain the address) and written to the audit log.
                logger.error("password reset email failed: %s", type(exc).__name__)
                with transaction.atomic():
                    emit("auth.password_reset_email_failed", user=user)
        return Response({"status": "accepted"}, status=status.HTTP_202_ACCEPTED)


class PasswordResetConfirmView(TenantAPIView):
    """Set a new password with the emailed link. The link works once and expires."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=PasswordResetConfirmSerializer,
        responses={
            200: PasswordResetDoneSerializer,
            400: error("invalid_request, invalid_reset_token or password_invalid."),
            403: error("origin_not_allowed."),
            429: error("rate_limited."),
        },
    )
    def post(self, request: Request) -> Response:
        if not _origin_allowed(request):
            return origin_refused()
        data = PasswordResetConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        verdict = throttle.attempt("confirm_ip", throttle.client_ip(request))
        if not verdict.allowed:
            return rate_limited(verdict)
        user = self._user_for(data.validated_data["uid"])
        if user is None or not default_token_generator.check_token(
            user, data.validated_data["token"]
        ):
            with transaction.atomic():
                emit("auth.password_reset_rejected", user=None, payload={"reason": "invalid_token"})
            return error_response(
                "invalid_reset_token",
                _("This password reset link is not valid or has expired."),
                status.HTTP_400_BAD_REQUEST,
            )
        new_password: str = data.validated_data["new_password"]
        problems = password_problems(new_password, user)
        if problems:
            return password_invalid(problems)
        with transaction.atomic():
            # Single use under concurrency (review F11): lock the user row, then re-check the
            # token against the locked row. The winner changes the password hash, which makes
            # the token invalid for the loser, who re-reads the row after the lock is released.
            locked = locking.lock_user(user.pk)  # FOR NO KEY UPDATE; see accounts/locking.py
            if locked is None or not default_token_generator.check_token(
                locked, data.validated_data["token"]
            ):
                emit("auth.password_reset_rejected", user=None, payload={"reason": "invalid_token"})
                return error_response(
                    "invalid_reset_token",
                    _("This password reset link is not valid or has expired."),
                    status.HTTP_400_BAD_REQUEST,
                )
            locked.set_password(new_password)
            locked.save(update_fields=["password"])
            tokens.invalidate_all_tokens(locked, "password_reset")
            emit("auth.password_reset_completed", user=locked)
        throttle.clear("login_account", locked.email)  # a completed reset lifts a login lock
        return Response({"status": "password_reset"})

    @staticmethod
    def _user_for(uid: str) -> User | None:
        try:
            pk = int(force_str(urlsafe_base64_decode(uid)))
        except (ValueError, TypeError, OverflowError, UnicodeDecodeError):
            return None
        return User.objects.filter(pk=pk, is_active=True).first()
