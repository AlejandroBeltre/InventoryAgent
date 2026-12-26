"""MFA endpoints under /api/auth/mfa/ (S2-02). Flow and rules are in accounts.mfa.

* POST mfa/verify/: challenge in the body; finishes a login with a TOTP or recovery code.
* POST mfa/enroll/begin/ and mfa/enroll/confirm/: access token or enrolment challenge; create
  the pending secret, then activate MFA (recovery codes shown once).
  Where policy requires MFA, begin also needs the administrator's one-time link (S2-26).
* POST mfa/replace/begin/ and mfa/replace/confirm/: move to a new authenticator (S2-26). Begin
  needs a fresh MFA proof and the password; confirm needs a code from the new authenticator.
* GET mfa/status/: access token; enabled, policy, step-up freshness.
* POST mfa/step-up/: access token; prove MFA now (stamps this login).
* POST mfa/recovery-codes/regenerate/ and mfa/disable/: access token plus a fresh MFA proof;
  disabling is refused where policy requires MFA.

Failure rules are the S2-01 ones: {"code","detail"} bodies; every attempt is COUNTED before the
code is checked (per IP in `mfa_ip`, and in the same per account and network lock and
account-wide ceiling the password uses, accounts.lockout, so a correct password plus wrong
codes locks the account for that network, or everywhere at the ceiling); a failed attempt
writes its audit event in its own atomic block and then RETURNS a response; a wrong code never
says which kind of code it was.
"""

from __future__ import annotations

from typing import Any, cast

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from tenants.api import TenantAPIView

from . import jwt, locking, lockout, mfa, throttle, tokens
from .audit_events import emit
from .authentication import MfaEnrolAuthentication
from .errors import error_response
from .models import MfaChallenge, User
from .permissions import TenantRequired
from .schema import (
    MfaDisableResponseSerializer,
    MfaEnrolBeginResponseSerializer,
    MfaEnrolConfirmResponseSerializer,
    MfaRecoveryCodesSerializer,
    MfaReplaceConfirmResponseSerializer,
    MfaStatusSerializer,
    MfaStepUpResponseSerializer,
    TokenWithUserSerializer,
    error,
)
from .serializers import (
    MfaCodeSerializer,
    MfaEnrolBeginSerializer,
    MfaEnrolConfirmSerializer,
    MfaVerifySerializer,
    PasswordConfirmSerializer,
)
from .step_up import FreshMfa, step_up_required
from .views import _origin_allowed, emit_locks, origin_refused, rate_limited, token_response

CHALLENGE_MESSAGES = {
    "mfa_challenge_expired": _("This sign-in step has expired. Sign in again."),
    "mfa_challenge_invalid": _("This sign-in step is not valid. Sign in again."),
}


def no_store(response: Response) -> Response:
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


def _challenge_error(code: str) -> Response:
    detail = CHALLENGE_MESSAGES.get(code, CHALLENGE_MESSAGES["mfa_challenge_invalid"])
    return error_response(code, detail, status.HTTP_401_UNAUTHORIZED)


def _unavailable() -> Response:
    return error_response(
        "token_invalid", _("The access token is not valid."), status.HTTP_401_UNAUTHORIZED
    )


def _ip_gate(request: Request) -> Response | None:
    verdict = throttle.attempt("mfa_ip", throttle.client_bucket(request))
    return None if verdict.allowed else rate_limited(verdict)


def _account_gate(request: Request, user: User) -> tuple[Response | None, lockout.Gate]:
    """Take a slot on the account's login lock for this network, and on its account-wide
    ceiling, BEFORE any code is checked (accounts.lockout)."""
    gate = lockout.begin(user.email, throttle.client_bucket(request))
    if gate.allowed:
        return None, gate
    emit_locks(user, pair=gate.pair_just_locked, account=gate.account_just_locked)
    return rate_limited(gate.verdict), gate


def _code_ok(request: Request, user: User, gate: lockout.Gate) -> None:
    """A correct code: give the ceiling slot back and clear this network's failures."""
    lockout.factor_ok(user.email, gate)
    lockout.succeeded(user.email, throttle.client_bucket(request))


def _wrong_code(
    request: Request,
    user: User,
    event: str,
    reason: str,
    status_code: int,
    *,
    answer: Response | None = None,
) -> Response:
    """Count the failure, record it (own transaction), and answer; never says which factor.
    `answer` replaces the wrong-code response (a wrong enrolment link counts the same way)."""
    failure = lockout.fail(user.email, throttle.client_bucket(request))
    with transaction.atomic():
        emit(event, user=user, actor=user, payload={"reason": reason})
    emit_locks(user, pair=failure.pair_just_locked, account=failure.account_just_locked)
    if failure.verdict.locked:
        return rate_limited(failure.verdict)
    return answer or error_response(
        "invalid_mfa_code", _("The verification code is not correct."), status_code
    )


def password_refused(request: Request, user: User, password: str, event: str) -> Response | None:
    """Ask a signed-in user for their password again: None when it is right, else the response.
    Counted per account (`mfa_password`) before it is checked; a failure is audited as `event`."""
    lock_seconds = int(settings.AUTH_LOCKOUT_SECONDS)
    identifier = str(user.pk)
    verdict = throttle.attempt("mfa_password", identifier, lockout=lock_seconds)
    if not verdict.allowed:
        return rate_limited(verdict)
    if user.check_password(password):
        throttle.clear("mfa_password", identifier)
        return None
    lock = throttle.register_failure("mfa_password", identifier, lockout=lock_seconds)
    with transaction.atomic():
        emit(event, user=user, actor=user, payload={"reason": "invalid_password"})
    if lock.locked:
        return rate_limited(lock)
    return error_response(
        "current_password_incorrect",
        _("The current password is not correct."),
        status.HTTP_400_BAD_REQUEST,
    )


def _link_refused(user: User, exc: mfa.MfaError) -> Response:
    """Audit an enrolment that stopped for want of a live link, and answer."""
    missing = isinstance(exc, mfa.MfaEnrolmentLinkRequired)
    with transaction.atomic():
        emit(
            "mfa.enroll_failed",
            user=user,
            actor=user,
            payload={"reason": "link_required" if missing else "invalid_link"},
        )
    return _link_error(exc)


def _link_error(exc: mfa.MfaError) -> Response:
    if isinstance(exc, mfa.MfaEnrolmentLinkRequired):
        return error_response(
            exc.code,
            _("Ask your administrator for a link to set up two-factor authentication."),
            status.HTTP_403_FORBIDDEN,
        )
    return error_response(
        exc.code,
        _("This setup link is not valid or has expired. Ask your administrator for a new one."),
        status.HTTP_400_BAD_REQUEST,
    )


def conflict(exc: mfa.MfaError) -> Response:
    messages = {
        "mfa_already_enabled": _("Two-factor authentication is already enabled."),
        "mfa_not_enabled": _("Two-factor authentication is not enabled."),
        "mfa_no_pending_enrolment": _("There is no two-factor setup in progress. Start one first."),
        "mfa_no_pending_replacement": _(
            "There is no authenticator change in progress, or it has expired. Start again."
        ),
    }
    if isinstance(exc, mfa.MfaRequiredByPolicy):
        return error_response(
            exc.code,
            _("Two-factor authentication is required for your account and cannot be turned off."),
            status.HTTP_403_FORBIDDEN,
        )
    return error_response(exc.code, messages[exc.code], status.HTTP_409_CONFLICT)


# ---- verify (second step of a login) ----------------------------------------------------


class MfaVerifyView(TenantAPIView):
    """Challenge + code in; access token (body) and refresh token (cookie) out."""

    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=MfaVerifySerializer,
        responses={
            200: TokenWithUserSerializer,
            400: error("invalid_request."),
            401: error("mfa_challenge_expired, mfa_challenge_invalid or invalid_mfa_code."),
            403: error("origin_not_allowed."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        if not _origin_allowed(request):
            return origin_refused()
        data = MfaVerifySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        blocked = _ip_gate(request)
        if blocked is not None:
            return blocked
        try:
            user, challenge = mfa.resolve_challenge(
                data.validated_data["challenge"], MfaChallenge.VERIFY
            )
        except mfa.MfaChallengeError as exc:
            return _challenge_error(exc.code)
        blocked, gate = _account_gate(request, user)
        if blocked is not None:
            return blocked
        try:
            with transaction.atomic():
                # S2-20 F1: the user row first (accounts/locking.py), then the credential and
                # recovery rows `check_code` locks, then the token insert and `last_login`.
                if locking.lock_user(user.pk) is None:
                    return _unavailable()
                result = mfa.check_code(user, data.validated_data["code"])
                if result.ok:
                    mfa.consume_challenge(challenge)
                    pair = tokens.issue_token_pair(user, mfa_verified_at=timezone.now())
                    User.objects.filter(pk=user.pk).update(last_login=timezone.now())
                    emit("auth.login_succeeded", user=user, actor=user)
                    mfa.emit_code_success(user, result, "mfa.verify_succeeded")
        except mfa.MfaChallengeError as exc:  # the challenge was used by a parallel request
            return _challenge_error(exc.code)
        if not result.ok:
            return _wrong_code(request, user, "mfa.verify_failed", result.reason, 401)
        _code_ok(request, user, gate)
        return token_response(pair, user)


# ---- enrolment -------------------------------------------------------------------------


def _pending(enrolment: mfa.Enrolment, **extra: int) -> Response:
    return no_store(
        Response(
            {
                "status": "pending",
                "secret": enrolment.secret,
                "otpauth_uri": enrolment.uri,
                "issuer": settings.MFA_ISSUER,
                **extra,
            }
        )
    )


class MfaEnrolBeginView(TenantAPIView):
    """Start enrolment: a new PENDING secret and its otpauth:// URI (the SPA draws the QR code).

    Callable with an access token (the password is asked again) or with the enrolment
    challenge from a login that policy stopped (`Authorization: Bearer <challenge>`). When
    policy requires MFA, `enrolment_link` must hold the token of the one-time link from an
    administrator.
    """

    authentication_classes = [MfaEnrolAuthentication]

    @extend_schema(
        request=MfaEnrolBeginSerializer,
        responses={
            200: MfaEnrolBeginResponseSerializer,
            400: error(
                "invalid_request (password required with an access token), "
                "current_password_incorrect or mfa_enrolment_link_invalid (unknown, used, "
                "replaced or expired)."
            ),
            403: error("mfa_enrolment_link_required or no_active_tenant."),
            409: error("mfa_already_enabled."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        via_challenge = isinstance(request.auth, MfaChallenge)
        data = MfaEnrolBeginSerializer(
            data=request.data, context={"password_required": not via_challenge}
        )
        data.is_valid(raise_exception=True)
        blocked = _ip_gate(request)
        if blocked is not None:
            return blocked
        if not via_challenge:
            refused = password_refused(
                request, user, data.validated_data["password"], "mfa.enroll_failed"
            )
            if refused is not None:
                return refused
        link: str | None = data.validated_data.get("enrolment_link")
        gate: lockout.Gate | None = None
        if link is not None:  # a guess at a link counts like a guess at a code
            blocked, gate = _account_gate(request, user)
            if blocked is not None:
                return blocked
        try:
            enrolment = mfa.begin_enrolment(user, link)
        except mfa.MfaAlreadyEnabled as exc:
            return conflict(exc)
        except mfa.MfaEnrolmentLinkRequired as exc:
            return _link_refused(user, exc)
        except mfa.MfaEnrolmentLinkInvalid as exc:
            return _wrong_code(
                request, user, "mfa.enroll_failed", "invalid_link", 400, answer=_link_error(exc)
            )
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        if gate is not None:
            _code_ok(request, user, gate)
        return _pending(enrolment)


class MfaEnrolConfirmView(TenantAPIView):
    """Activate MFA with a code from the new authenticator. Returns the recovery codes ONCE.

    With an enrolment challenge this also completes the interrupted login: the challenge is
    consumed, tokens are issued and the response is the usual token response plus the codes.
    """

    authentication_classes = [MfaEnrolAuthentication]

    @extend_schema(
        request=MfaEnrolConfirmSerializer,
        responses={
            200: MfaEnrolConfirmResponseSerializer,
            400: error("invalid_request, invalid_mfa_code or mfa_enrolment_link_invalid."),
            401: error("token_invalid, token_expired, or an expired or invalid challenge."),
            403: error("mfa_enrolment_link_required or no_active_tenant."),
            409: error("mfa_already_enabled or mfa_no_pending_enrolment."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        data = MfaEnrolConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        blocked = _ip_gate(request)
        if blocked is not None:
            return blocked
        blocked, gate = _account_gate(request, user)
        if blocked is not None:
            return blocked
        auth = request.auth
        issued: list[tokens.TokenPair] = []

        def finish_login(locked: User) -> None:
            if isinstance(auth, MfaChallenge):
                mfa.consume_challenge(auth)
                pair = tokens.issue_token_pair(locked, mfa_verified_at=timezone.now())
                issued.append(pair)
                tokens.revoke_other_families(locked, pair.family_id, tokens.REVOKED_BY_ENROLMENT)
                User.objects.filter(pk=locked.pk).update(last_login=timezone.now())
                emit("auth.login_succeeded", user=locked, actor=locked)
            else:
                jti = cast(jwt.Claims, auth).jti
                mfa.stamp_current_login(locked, jti)
                family = tokens.family_of_access(jti)
                if family is not None:  # a session that predates MFA must not survive it
                    tokens.revoke_other_families(locked, family, tokens.REVOKED_BY_ENROLMENT)

        try:
            codes = mfa.confirm_enrolment(user, data.validated_data["code"], within=finish_login)
        except (mfa.MfaAlreadyEnabled, mfa.MfaNoPendingEnrolment) as exc:
            return conflict(exc)
        except (mfa.MfaEnrolmentLinkRequired, mfa.MfaEnrolmentLinkInvalid) as exc:
            return _link_refused(user, exc)  # the code was right: nothing to count
        except mfa.MfaChallengeError as exc:
            return _challenge_error(exc.code)
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        if codes is None:
            return _wrong_code(request, user, "mfa.enroll_failed", "invalid_code", 400)
        _code_ok(request, user, gate)
        if issued:
            response = token_response(issued[0], user)
            response.data["recovery_codes"] = codes
            response.data["status"] = "enabled"
            return response
        return no_store(Response({"status": "enabled", "recovery_codes": codes}))


# ---- replace the authenticator (S2-26) -----------------------------------------------------------


class MfaReplaceBeginView(TenantAPIView):
    """Start moving to a new authenticator. The current one keeps working until the new one is
    confirmed. Needs a fresh MFA proof (a recovery code counts) and the password again."""

    permission_classes = [TenantRequired, FreshMfa]

    @extend_schema(
        request=PasswordConfirmSerializer,
        responses={
            200: MfaEnrolBeginResponseSerializer,
            400: error("invalid_request or current_password_incorrect."),
            403: error("step_up_required or no_active_tenant."),
            409: error("mfa_not_enabled."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        data = PasswordConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        blocked = _ip_gate(request) or password_refused(
            request, user, data.validated_data["password"], "mfa.replace_failed"
        )
        if blocked is not None:
            return blocked
        try:
            enrolment = mfa.begin_replacement(user)
        except mfa.MfaNotEnabled as exc:
            return conflict(exc)
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        return _pending(enrolment, expires_in=int(settings.MFA_REPLACEMENT_SECONDS))


class MfaReplaceConfirmView(TenantAPIView):
    """Switch to the new authenticator with a code from it. Returns new recovery codes ONCE and
    ends every other session of the user."""

    @extend_schema(
        request=MfaEnrolConfirmSerializer,
        responses={
            200: MfaReplaceConfirmResponseSerializer,
            400: error("invalid_request or invalid_mfa_code."),
            409: error("mfa_not_enabled or mfa_no_pending_replacement."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        data = MfaEnrolConfirmSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        blocked = _ip_gate(request)
        if blocked is not None:
            return blocked
        blocked, gate = _account_gate(request, user)
        if blocked is not None:
            return blocked
        try:
            codes = mfa.confirm_replacement(
                user, data.validated_data["code"], jti=cast(jwt.Claims, request.auth).jti
            )
        except (mfa.MfaNotEnabled, mfa.MfaNoPendingReplacement) as exc:
            return conflict(exc)
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        if codes is None:
            return _wrong_code(request, user, "mfa.replace_failed", "invalid_code", 400)
        _code_ok(request, user, gate)
        return no_store(Response({"status": "replaced", "recovery_codes": codes}))


# ---- status, step-up, recovery codes, disable -----------------------------------------------


class MfaStatusView(TenantAPIView):
    """Where the caller stands: enabled, pending, required by policy, step-up freshness."""

    @extend_schema(responses={200: MfaStatusSerializer})
    def get(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        claims = cast(jwt.Claims, request.auth)
        policy = mfa.policy_for(user)
        window = mfa.default_window_minutes()
        return no_store(
            Response(
                {
                    "enabled": mfa.is_enabled(user),
                    "enrolment_pending": mfa.has_pending_enrolment(user),
                    "required": policy.required,
                    "required_reason": policy.reason,
                    "recovery_codes_remaining": mfa.recovery_codes_remaining(user),
                    "step_up": {
                        "fresh": mfa.has_fresh_mfa(user, claims.jti, window),
                        "max_age_minutes": window,
                    },
                }
            )
        )


class MfaStepUpView(TenantAPIView):
    """Prove MFA now (a TOTP or recovery code): stamps this login so `step_up_required` passes."""

    @extend_schema(
        request=MfaCodeSerializer,
        responses={
            200: MfaStepUpResponseSerializer,
            400: error("invalid_request or invalid_mfa_code."),
            409: error("mfa_not_enabled."),
            429: error("rate_limited or account_locked."),
        },
    )
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        claims = cast(jwt.Claims, request.auth)
        data = MfaCodeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if not mfa.is_enabled(user):
            return conflict(mfa.MfaNotEnabled("MFA is not enabled"))
        blocked = _ip_gate(request)
        if blocked is not None:
            return blocked
        blocked, gate = _account_gate(request, user)
        if blocked is not None:
            return blocked
        try:
            with transaction.atomic():
                # The user row first (accounts/locking.py): the stamp locks a token row after
                # `check_code` locked the credential, the reverse of an administrator's reset.
                if locking.lock_user(user.pk) is None:
                    return _unavailable()
                result = mfa.check_code(user, data.validated_data["code"])
                if result.ok:
                    mfa.stamp_current_login(user, claims.jti)
                    mfa.emit_code_success(user, result, "mfa.step_up_succeeded")
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        if not result.ok:
            return _wrong_code(request, user, "mfa.step_up_failed", result.reason, 400)
        _code_ok(request, user, gate)
        return no_store(
            Response(
                {
                    "status": "verified",
                    "max_age_minutes": mfa.default_window_minutes(),
                }
            )
        )


class MfaRecoveryCodesRegenerateView(TenantAPIView):
    """Replace the recovery codes (the old set stops working). Needs a fresh MFA proof."""

    permission_classes = [TenantRequired, FreshMfa]

    @extend_schema(
        request=None,
        responses={
            200: MfaRecoveryCodesSerializer,
            403: error("step_up_required or no_active_tenant."),
            409: error("mfa_not_enabled."),
        },
    )
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        try:
            codes = mfa.regenerate_recovery_codes(user)
        except mfa.MfaNotEnabled as exc:
            return conflict(exc)
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        return no_store(Response({"recovery_codes": codes}))


class MfaDisableView(TenantAPIView):
    """Turn MFA off. Needs a fresh MFA proof, and is refused where policy requires MFA."""

    @extend_schema(
        request=None,
        responses={
            200: MfaDisableResponseSerializer,
            403: error("step_up_required, mfa_required_by_policy or no_active_tenant."),
            409: error("mfa_not_enabled."),
        },
    )
    @step_up_required()
    def post(self, request: Request) -> Response:
        user = request.user
        assert isinstance(user, User)  # noqa: S101
        try:
            mfa.disable(user)
        except (mfa.MfaNotEnabled, mfa.MfaRequiredByPolicy) as exc:
            return conflict(exc)
        except mfa.MfaAccountUnavailable:
            return _unavailable()
        return no_store(Response({"status": "disabled"}))
