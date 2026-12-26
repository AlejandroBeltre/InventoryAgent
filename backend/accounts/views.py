"""Authentication endpoints (S2-01): login, token refresh, logout, me, password change and reset.

Authentication is JWT (see accounts.tokens). Every view uses TenantAPIView, so the tenant
context is set from the authenticated user and restored in a finally (option C). The
default permission is TenantRequired (option B); the views below that opt out say so, and
tests pin exactly which ones (tests/test_auth_api.py).

Failure rules:

* every failure is {"code", "detail"} with a stable code (accounts.errors);
* known and unknown emails get the same status, body and work (no enumeration);
* failed attempts are counted BEFORE the password is checked and persist (accounts.throttle);
* login lockout is per (account, client network) plus an account-wide ceiling (accounts.lockout);
* failed logins reach the audit log as one summary per window (accounts.login_failures);
* the reset email is sent by a Celery task (accounts.tasks), never inside the request;
* a failure writes its audit event inside its own atomic block and then RETURNS a response
  (never raises afterwards), so the event survives the failed request.
"""

from __future__ import annotations

from typing import Any, cast

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from tenants.api import TenantAPIView

from . import jwt, locking, lockout, login_failures, mfa, tasks, throttle, tokens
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
                "currency_code": membership.tenant.currency_code,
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


def note_locks(user: User | None, address: str, *, pair: bool, account: bool) -> None:
    """Record the locks a login attempt put on (S2-27 review F1).

    For a real account (active or not): `emit_locks`, an immediate `auth.account_locked`
    (bounded by the number of users). For an email that matches no account: one count each in
    the per-window summary (accounts.login_failures, reasons locked_account_ip /
    locked_account), so random unknown emails cannot grow the platform log. Both paths make
    one write per lock; the response is the same.
    """
    if user is not None:
        emit_locks(user, pair=pair, account=account)
        return
    if pair:
        login_failures.record(None, "locked_account_ip", address)
    if account:
        login_failures.record(None, "locked_account", address)


def emit_locks(user: User | None, *, pair: bool, account: bool) -> None:
    """One `auth.account_locked` per lock this call put on (own transaction; S2-27).

    `scope` says which: `account_ip` (this account, from one client network) or `account`
    (the account-wide ceiling: locked everywhere). Nothing about the network is stored here.
    """
    if not (pair or account):
        return
    with transaction.atomic():
        if pair:
            emit(
                "auth.account_locked",
                user=user,
                payload={"lockout_seconds": lockout.pair_lockout(), "scope": "account_ip"},
            )
        if account:
            emit(
                "auth.account_locked",
                user=user,
                payload={"lockout_seconds": lockout.account_lockout(), "scope": "account"},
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
        address = throttle.client_ip(request)  # trusted-proxy rule, never raw X-Forwarded-For
        bucket = throttle.network_bucket(address)

        ip_verdict = throttle.attempt("login_ip", bucket)
        if not ip_verdict.allowed:
            return rate_limited(ip_verdict)
        gate = lockout.begin(email, bucket)
        if not gate.allowed:
            if gate.pair_just_locked or gate.account_just_locked:
                note_locks(
                    User.objects.filter(email=email).first(),
                    address,
                    pair=gate.pair_just_locked,
                    account=gate.account_just_locked,
                )
            return rate_limited(gate.verdict)

        # Django's backend hashes a dummy password when the user does not exist, and
        # returns None for an inactive user after checking the password: same work either way.
        user = authenticate(request, username=email, password=password)
        if user is None:
            failure = lockout.fail(email, bucket)
            known = User.objects.filter(email=email).first()
            reason = (
                "user_inactive"
                if known is not None and not known.is_active
                else "invalid_credentials"
            )
            # The locks first (immediate for a real account, summarised for an unknown email).
            note_locks(
                known, address, pair=failure.pair_just_locked, account=failure.account_just_locked
            )
            login_failures.record(known, reason, address)  # summarised per window (review F4)
            if failure.verdict.locked:
                return rate_limited(failure.verdict)
            return error_response(
                "invalid_credentials",
                _("The email or password is not correct."),
                status.HTTP_401_UNAUTHORIZED,
            )

        assert isinstance(user, User)  # noqa: S101 - narrows the type for mypy
        lockout.factor_ok(email, gate)  # the ceiling counts failures only
        run_post_password_hooks(request, user)  # MFA extension point (S2-02)
        with transaction.atomic():
            pair = tokens.issue_token_pair(user)
            User.objects.filter(pk=user.pk).update(last_login=timezone.now())
            emit("auth.login_succeeded", user=user, actor=user)
        lockout.succeeded(email, bucket)
        return token_response(pair, user)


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
        verdict = throttle.attempt("refresh_ip", throttle.client_bucket(request))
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


def relogin_for_mfa() -> Response:
    """MFA became required after this sign-in, which carries no proof: sign in again."""
    return error_response(
        "mfa_required_relogin",
        _("Two-factor authentication is required. Sign in again."),
        status.HTTP_401_UNAUTHORIZED,
    )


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
            401: error(
                "mfa_required_relogin (MFA became required since this sign-in), token_invalid or "
                "token_expired."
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
        lock_seconds = int(settings.AUTH_LOCKOUT_SECONDS)
        identifier = str(user.pk)
        verdict = throttle.attempt("pwchange_account", identifier, lockout=lock_seconds)
        if not verdict.allowed:
            return rate_limited(verdict)
        if not user.check_password(data.validated_data["current_password"]):
            lock = throttle.register_failure("pwchange_account", identifier, lockout=lock_seconds)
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
            # S2-26 review F4: an administrator's reset (or an enrolment) may have ended this
            # login since the checks above; it must not come back with fresh tokens.
            locked = locking.lock_user(user.pk)
            jti = cast(jwt.Claims, request.auth).jti
            if locked is None or not tokens.is_live_login(locked, jti):
                return error_response(
                    "token_invalid",
                    _("The access token is not valid."),
                    status.HTTP_401_UNAUTHORIZED,
                )
            # S2-26 re-review R1: a login without a proof must not be renewed once policy needs MFA.
            if not has_mfa and mfa.requires_mfa_proof(locked):
                return relogin_for_mfa()
            user = locked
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


class PasswordResetRequestView(TenantAPIView):
    """Always answers 202 with the same body, whether or not the email exists."""

    # S2-27 (review F5): the email is sent by the Celery task `accounts.send_password_reset_email`.
    # Known and unknown emails do the same synchronous work here: one audit event in its own
    # transaction, then one enqueue (`user_id=None` for an unknown or inactive email). A broker
    # failure raises for both alike (loud, and still no difference between them). Kept as a
    # comment, not in the docstring, because the docstring is the public OpenAPI description.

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
        ip_verdict = throttle.attempt("reset_ip", throttle.client_bucket(request))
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
        tasks.send_password_reset_email.delay(user.pk if user is not None else None)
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
        verdict = throttle.attempt("confirm_ip", throttle.client_bucket(request))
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
        lockout.clear_account(locked.email)  # a completed reset lifts every login lock (S2-27)
        return Response({"status": "password_reset"})

    @staticmethod
    def _user_for(uid: str) -> User | None:
        try:
            pk = int(force_str(urlsafe_base64_decode(uid)))
        except (ValueError, TypeError, OverflowError, UnicodeDecodeError):
            return None
        return User.objects.filter(pk=pk, is_active=True).first()
