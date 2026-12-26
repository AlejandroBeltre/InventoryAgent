"""TOTP multi-factor authentication: policy, enrolment, verification, step-up (S2-02).

Trust and flow, in one place:

* POLICY is read from the database on every use, never from a token: MFA is required for the
  approver role (including the elevated approver), for the admin role (owner decision
  2026-12-26: an admin can reset an approver's MFA) and, when the tenant setting
  `Tenant.require_mfa_for_all` is on, for every member (FR-A4).
* LOGIN. The `post_password_hook` (registered in settings.AUTH_POST_PASSWORD_HOOKS) runs after
  the password is verified and before any token exists. A user with MFA enabled gets
  `mfa_required` and a challenge; a user whom policy requires to use MFA but who has not
  enrolled gets `mfa_enrollment_required` and an enrolment challenge. No access or refresh
  token is issued until the second factor is proven (views: POST /api/auth/mfa/verify/, or
  the enrolment confirmation).
* The CHALLENGE is a JWT of its own `type` (`mfa_challenge`) with the fixed claim set (no
  claim was added) plus a database record (`MfaChallenge`: purpose, expiry, single use). The
  access-token authenticator refuses it by type, so it reaches no ordinary endpoint.
* CODES are TOTP codes (accounts.totp) or recovery codes. Each TOTP time step can be accepted
  once (`last_used_step`, advanced by a conditional UPDATE under a row lock); each recovery code
  can be used once (conditional UPDATE). Callers count every attempt in accounts.throttle BEFORE
  calling `check_code`, so wrong codes lock the account exactly like wrong passwords.
* STEP-UP: a successful code at /api/auth/mfa/step-up/ (or at login) stamps
  `RefreshTokenRecord.mfa_verified_at`. `has_fresh_mfa` reads the newest stamp of the current
  login family and requires an enabled credential, so a user without MFA can never satisfy it.
* FIRST ENROLMENT (S2-26). Where policy requires MFA the password is not enough to enrol: the
  user also needs the one-time link an administrator issued (accounts.enrolment_links). A user
  who turns MFA on by choice, from a session, needs only the password again.
* REPLACE (S2-26). `begin_replacement` stores a new secret beside the active one, which keeps
  working until `confirm_replacement` proves the new authenticator and swaps them in one write.
* ADMIN RESET (S2-26). `admin_reset` removes the credential and codes, ends every session and
  sets `User.mfa_reset_pending`: MFA is then required, and enrolling again needs a link.
* Every state change records its AuditEvent in the same transaction (accounts.audit_events);
  payloads hold ids and short fixed reasons, never a secret, code or hash.

Functions that write take a locked user row first (`_lock_user`), so every MFA change of one
user is serialised on PostgreSQL. Nothing here swallows an exception.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from audit.services import record_platform_event
from django.conf import settings
from django.db import transaction
from django.db.models import (
    BooleanField,
    Case,
    DateTimeField,
    Exists,
    ExpressionWrapper,
    IntegerField,
    Max,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.request import Request

from . import enrolment_links, locking, mfa_crypto, tokens, totp
from .audit_events import emit
from .errors import AuthApiError
from .models import (
    Membership,
    MfaChallenge,
    MfaCredential,
    MfaEnrolmentLink,
    MfaRecoveryCode,
    RefreshTokenRecord,
    User,
)
from .roles import Role

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
METHOD_TOTP = "totp"
METHOD_RECOVERY = "recovery"
_TOTP_SHAPE = re.compile(r"[0-9]{6}")
_RECOVERY_SHAPE = re.compile(r"[A-Za-z2-7]{4}(?:-?[A-Za-z2-7]{4}){3}")
# Approver includes the elevated approver (same role).
MFA_ROLES = frozenset({Role.APPROVER.value, Role.ADMIN.value})
STATE_ON, STATE_PENDING, STATE_OFF = "on", "pending", "off"
STATES = (STATE_ON, STATE_PENDING, STATE_OFF)
_PURGE_BATCH = 100
_PURGE_AFTER = timedelta(days=1)


class MfaError(Exception):
    """Base class. `code` is the public error code the view returns."""

    code = "mfa_error"


class MfaChallengeError(MfaError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class MfaAlreadyEnabled(MfaError):
    code = "mfa_already_enabled"


class MfaNotEnabled(MfaError):
    code = "mfa_not_enabled"


class MfaNoPendingEnrolment(MfaError):
    code = "mfa_no_pending_enrolment"


class MfaNoPendingReplacement(MfaError):
    code = "mfa_no_pending_replacement"


class MfaEnrolmentLinkRequired(MfaError):
    code = "mfa_enrolment_link_required"


class MfaEnrolmentLinkInvalid(MfaError):
    code = "mfa_enrolment_link_invalid"


class MfaRequiredByPolicy(MfaError):
    code = "mfa_required_by_policy"


class MfaAccountUnavailable(MfaError):
    code = "token_invalid"  # the user is gone or deactivated since the request was authenticated


@dataclass(frozen=True)
class Policy:
    required: bool
    reason: str | None  # "role_approver" | "role_admin" | "tenant_setting" | "admin_reset" | None


@dataclass(frozen=True)
class CodeResult:
    ok: bool
    method: str | None = None  # METHOD_TOTP | METHOD_RECOVERY, when ok
    reason: str = ""  # "invalid_code" | "code_reused", when not ok
    remaining_recovery: int | None = None  # after a recovery code was used


# ---- policy ------------------------------------------------------------------------------


def policy_for(user: User) -> Policy:
    """Is MFA required for `user`? Read from the database now (never from a token)."""
    membership = user.get_active_membership()
    if membership is not None:
        if membership.role in MFA_ROLES:
            return Policy(True, f"role_{membership.role}")
        if membership.tenant.require_mfa_for_all:
            return Policy(True, "tenant_setting")
    if user.mfa_reset_pending:  # also without an active membership: a reset never fails open
        return Policy(True, "admin_reset")
    return Policy(False, None)


def annotate_members(members: QuerySet[Membership]) -> QuerySet[Membership]:
    """Add each member's MFA state to a (tenant-scoped) membership queryset, for the member list.

    `mfa_required` is `policy_for` written as SQL, so the list can filter on it and needs no query
    per row; tests/test_member_list.py checks that the two agree. Adds `active` (user and
    membership), `mfa_state` (on, pending, off), `mfa_required`, `mfa_missing` (an active member
    who must use MFA and does not), `mfa_rank` (sort key, most urgent first) and
    `link_expires_at` (the live enrolment link of an active member). Call it with a tenant set.
    """
    credentials = MfaCredential.objects.filter(user_id=OuterRef("user_id"))
    links = MfaEnrolmentLink.objects.live(_now()).filter(user_id=OuterRef("user_id"))
    by_policy = Q(role__in=MFA_ROLES) | Q(tenant__require_mfa_for_all=True)
    return (
        members.annotate(
            active=_boolean(Q(is_active=True, user__is_active=True)),
            mfa_state=Case(
                When(Exists(credentials.filter(confirmed_at__isnull=False)), then=Value(STATE_ON)),
                When(Exists(credentials), then=Value(STATE_PENDING)),
                default=Value(STATE_OFF),
            ),
        )
        .annotate(
            mfa_required=_boolean((Q(active=True) & by_policy) | Q(user__mfa_reset_pending=True)),
            link_expires_at=Case(
                When(active=True, then=Subquery(links.values("expires_at")[:1])),
                output_field=DateTimeField(null=True),
            ),
        )
        .annotate(
            mfa_missing=_boolean(Q(active=True, mfa_required=True) & ~Q(mfa_state=STATE_ON)),
        )
        .annotate(
            mfa_rank=Case(
                When(active=False, then=Value(4)),
                When(mfa_missing=True, then=Value(0)),
                When(mfa_state=STATE_PENDING, then=Value(1)),
                When(mfa_state=STATE_OFF, then=Value(2)),
                default=Value(3),
                output_field=IntegerField(),
            ),
        )
    )


def _boolean(condition: Q) -> ExpressionWrapper[Q]:
    return ExpressionWrapper(condition, output_field=BooleanField())


def is_enabled(user: User) -> bool:
    return MfaCredential.objects.filter(user_id=user.pk, confirmed_at__isnull=False).exists()


def has_pending_enrolment(user: User) -> bool:
    return MfaCredential.objects.filter(user_id=user.pk, confirmed_at__isnull=True).exists()


def recovery_codes_remaining(user: User) -> int:
    return MfaRecoveryCode.objects.filter(user_id=user.pk, used_at__isnull=True).count()


# ---- small helpers -------------------------------------------------------------------------


def _now() -> datetime:
    return timezone.now()


def _lock_user(user: User) -> User:
    """Lock the user's row for this transaction (serialises every MFA change of the user)."""
    locked = locking.lock_user(user.pk)  # FOR NO KEY UPDATE, first in the lock order (locking.py)
    if locked is None:
        raise MfaAccountUnavailable("the user is not active")
    return locked


def classify_code(code: str) -> str | None:
    """METHOD_TOTP for six digits, METHOD_RECOVERY for a recovery-code shape, else None."""
    if _TOTP_SHAPE.fullmatch(code):
        return METHOD_TOTP
    if _RECOVERY_SHAPE.fullmatch(code):
        return METHOD_RECOVERY
    return None


def is_valid_code_shape(code: str) -> bool:
    return classify_code(code) is not None


def _normal_recovery(code: str) -> str:
    return code.replace("-", "").upper()


def _hash_recovery(salt: str, code: str) -> str:
    return hmac.new(bytes.fromhex(salt), code.encode("ascii"), hashlib.sha256).hexdigest()


def _new_recovery_code() -> str:
    raw = base64.b32encode(secrets.token_bytes(10)).decode("ascii")  # 80 bits
    return "-".join(raw[i : i + 4] for i in range(0, 16, 4))


# ---- verifying a code ----------------------------------------------------------------------


def check_code(user: User, code: str, now: datetime | None = None) -> CodeResult:
    """Check `code` against the user's ACTIVE credential and spend it. Call inside atomic().

    A TOTP code is accepted when it matches a step within one step of now AND that step is newer
    than the last accepted one (replay refusal); the row lock plus the conditional UPDATE make
    that hold under concurrency. A recovery code is accepted once. No write happens on failure.
    The caller must have counted the attempt (accounts.throttle) before calling.
    """
    moment = now or _now()
    method = classify_code(code)
    credential = (
        MfaCredential.objects.select_for_update()
        .filter(user_id=user.pk, confirmed_at__isnull=False)
        .first()
    )
    if credential is None or method is None:
        return CodeResult(False, reason="invalid_code")
    if method == METHOD_TOTP:
        return _check_totp(credential, code, moment)
    return _check_recovery(user, code, moment)


def _check_totp(credential: MfaCredential, code: str, moment: datetime) -> CodeResult:
    secret = mfa_crypto.open_sealed(
        credential.key_id, credential.secret_encrypted, credential.user_id
    )
    step = totp.match_step(secret, code, moment.timestamp())
    if step is None:
        return CodeResult(False, reason="invalid_code")
    won = (
        MfaCredential.objects.filter(pk=credential.pk)
        .filter(Q(last_used_step__isnull=True) | Q(last_used_step__lt=step))
        .update(last_used_step=step)
    )
    if won != 1:
        return CodeResult(False, reason="code_reused")
    return CodeResult(True, METHOD_TOTP)


def _check_recovery(user: User, code: str, moment: datetime) -> CodeResult:
    normal = _normal_recovery(code)
    matched: MfaRecoveryCode | None = None
    for row in MfaRecoveryCode.objects.select_for_update().filter(
        user_id=user.pk, used_at__isnull=True
    ):
        if hmac.compare_digest(_hash_recovery(row.salt, normal), row.code_hash):
            matched = row  # no early exit: the work does not depend on which code matched
    if matched is None:
        return CodeResult(False, reason="invalid_code")
    won = MfaRecoveryCode.objects.filter(pk=matched.pk, used_at__isnull=True).update(used_at=moment)
    if won != 1:
        return CodeResult(False, reason="code_reused")
    return CodeResult(True, METHOD_RECOVERY, remaining_recovery=recovery_codes_remaining(user))


def emit_code_success(user: User, result: CodeResult, event: str) -> None:
    """The audit events of a successful code: `event` (verify or step-up) and, for a recovery
    code, `mfa.recovery_code_used`. Call inside the transaction that spent the code."""
    emit(event, user=user, actor=user, payload={"method": result.method})
    if result.method == METHOD_RECOVERY:
        emit(
            "mfa.recovery_code_used",
            user=user,
            actor=user,
            payload={"remaining": result.remaining_recovery},
        )


# ---- enrolment -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Enrolment:
    secret: str  # base32, for manual entry; shown once, only at this call
    uri: str  # otpauth:// provisioning URI (the frontend renders the QR code)

    def __repr__(self) -> str:  # a traceback or log line must not show the secret
        return "Enrolment()"


def _require_membership(locked: User) -> None:
    """Policy is read from the membership, so without an active one there is nothing to decide
    whether a link is needed: refuse (it ended after the request was authorised)."""
    if locked.get_active_membership() is None:
        raise MfaAccountUnavailable("the user has no active membership")


def begin_enrolment(user: User, link_token: str | None = None) -> Enrolment:
    """Create (or replace) the PENDING credential. Enables nothing, locks nobody out.

    Where policy requires MFA, `link_token` must be the user's live enrolment link; the pending
    secret is tied to that link. A link that is given is always checked, never ignored.
    """
    with transaction.atomic():
        locked = _lock_user(user)
        existing = MfaCredential.objects.select_for_update().filter(user_id=locked.pk).first()
        if existing is not None and existing.is_confirmed:
            raise MfaAlreadyEnabled("MFA is already enabled")
        link_id: int | None = None
        if link_token is not None:
            link_id = enrolment_links.find_live(locked, link_token)
            if link_id is None:
                raise MfaEnrolmentLinkInvalid("the enrolment link is not live")
        elif policy_for(locked).required:
            raise MfaEnrolmentLinkRequired("this enrolment needs an enrolment link")
        _require_membership(locked)
        secret = totp.generate_secret()
        key_id, sealed = mfa_crypto.seal(secret, locked.pk)
        if existing is None:
            MfaCredential.objects.create(
                user=locked,
                key_id=key_id,
                secret_encrypted=sealed,
                created_at=_now(),
                enrolment_link_id=link_id,
            )
        else:
            MfaCredential.objects.filter(pk=existing.pk).update(
                key_id=key_id,
                secret_encrypted=sealed,
                created_at=_now(),
                last_used_step=None,
                enrolment_link_id=link_id,
            )
        emit("mfa.enroll_started", user=locked, actor=locked)
    return Enrolment(secret, totp.provisioning_uri(secret, locked.email, settings.MFA_ISSUER))


def confirm_enrolment(
    user: User, code: str, *, within: Callable[[User], None] | None = None
) -> list[str] | None:
    """Activate MFA when `code` is valid for the pending secret. Returns the recovery codes
    (shown once, stored only as salted hashes), or None when the code is wrong (nothing written).

    `within`, when given, is called inside the same transaction after the credential
    is activated (the forced-enrolment login uses it to consume the challenge and issue tokens,
    so either everything happens or nothing does).

    The policy is read again here: a secret that was made pending without a link (before the
    user became an approver, say) cannot be confirmed once a link is needed.
    """
    with transaction.atomic():
        locked = _lock_user(user)
        credential = MfaCredential.objects.select_for_update().filter(user_id=locked.pk).first()
        if credential is None:
            raise MfaNoPendingEnrolment("There is no enrolment in progress")
        if credential.is_confirmed:
            raise MfaAlreadyEnabled("MFA is already enabled")
        if _TOTP_SHAPE.fullmatch(code) is None:
            return None
        secret = mfa_crypto.open_sealed(
            credential.key_id, credential.secret_encrypted, credential.user_id
        )
        step = totp.match_step(secret, code, _now().timestamp())
        if step is None:
            return None
        MfaCredential.objects.filter(pk=credential.pk).update(
            confirmed_at=_now(), last_used_step=step
        )
        _require_membership(locked)
        with_link = credential.enrolment_link_id is not None
        if credential.enrolment_link_id is not None:
            if not enrolment_links.spend(locked, credential.enrolment_link_id):
                raise MfaEnrolmentLinkInvalid("the enrolment link is no longer live")
        elif policy_for(locked).required:
            raise MfaEnrolmentLinkRequired("this enrolment was started without a link")
        enrolment_links.revoke_live(locked)
        if locked.mfa_reset_pending:
            User.objects.filter(pk=locked.pk).update(mfa_reset_pending=False)
            locked.mfa_reset_pending = False
        codes = _replace_recovery_codes(locked)
        emit(
            "mfa.enroll_confirmed",
            user=locked,
            actor=locked,
            payload={"codes_issued": len(codes), "with_link": with_link},
        )
        if within is not None:
            within(locked)
    return codes


# ---- replacing the authenticator (S2-26) -----------------------------------------------------


def begin_replacement(user: User) -> Enrolment:
    """Store a new secret beside the active one, which keeps working. The caller enforces fresh
    MFA and the password. Starting again discards the previous unconfirmed secret."""
    with transaction.atomic():
        locked = _lock_user(user)
        if not is_enabled(locked):
            raise MfaNotEnabled("MFA is not enabled")
        secret = totp.generate_secret()
        key_id, sealed = mfa_crypto.seal(secret, locked.pk)
        MfaCredential.objects.filter(user_id=locked.pk).update(
            replacement_key_id=key_id,
            replacement_secret_encrypted=sealed,
            replacement_started_at=_now(),
        )
        emit("mfa.replace_started", user=locked, actor=locked)
    return Enrolment(secret, totp.provisioning_uri(secret, locked.email, settings.MFA_ISSUER))


def confirm_replacement(user: User, code: str, *, jti: str) -> list[str] | None:
    """Switch to the new authenticator when `code` comes from it. Returns new recovery codes (the
    old set stops working, it may have been lost with the old phone), or None when the code is
    wrong (nothing written). The login behind `jti` stays, stamped with this proof; every other
    login of the user ends.
    """
    with transaction.atomic():
        locked = _lock_user(user)
        credential = MfaCredential.objects.select_for_update().filter(user_id=locked.pk).first()
        if credential is None or not credential.is_confirmed:
            raise MfaNotEnabled("MFA is not enabled")
        started = credential.replacement_started_at
        lifetime = timedelta(seconds=int(settings.MFA_REPLACEMENT_SECONDS))
        if started is None or _now() - started > lifetime:
            raise MfaNoPendingReplacement("There is no replacement in progress")
        if _TOTP_SHAPE.fullmatch(code) is None:
            return None
        secret = mfa_crypto.open_sealed(
            credential.replacement_key_id, credential.replacement_secret_encrypted, locked.pk
        )
        step = totp.match_step(secret, code, _now().timestamp())
        if step is None:
            return None
        MfaCredential.objects.filter(pk=credential.pk).update(
            key_id=credential.replacement_key_id,
            secret_encrypted=credential.replacement_secret_encrypted,
            confirmed_at=_now(),
            last_used_step=step,
            replacement_key_id="",
            replacement_secret_encrypted="",
            replacement_started_at=None,
        )
        codes = _replace_recovery_codes(locked)
        stamp_current_login(locked, jti)
        family = tokens.family_of_access(jti)
        if family is None:
            raise MfaAccountUnavailable("the login behind this token is no longer active")
        tokens.revoke_other_families(locked, family, tokens.REVOKED_BY_REPLACEMENT)
        emit("mfa.replaced", user=locked, actor=locked, payload={"codes_issued": len(codes)})
    return codes


# ---- administrator reset (S2-26) ---------------------------------------------------------------


def self_made(locked: User) -> bool:
    """True when the user's active MFA was not set up with a link of the CURRENT tenant, so only
    the password vouched for it (S2-26 review F1). Call with the user locked, in the tenant."""
    credential = MfaCredential.objects.filter(user_id=locked.pk, confirmed_at__isnull=False).first()
    if credential is None:
        return False
    link_id = credential.enrolment_link_id
    return link_id is None or not MfaEnrolmentLink.objects.filter(pk=link_id).exists()


def admin_reset(locked: User, *, actor: User | None, reason: str = "requested") -> None:
    """Remove the user's authenticator and recovery codes and end every session.

    Call only from accounts.services (which authorises `actor`), inside its transaction, with
    `locked` from locking.lock_user. Until the user enrols again with an enrolment link,
    `mfa_reset_pending` keeps MFA required, so the password alone neither signs in nor enrols.
    """
    if not is_enabled(locked):
        raise MfaNotEnabled("MFA is not enabled")
    User.objects.filter(pk=locked.pk).update(mfa_reset_pending=True)
    locked.mfa_reset_pending = True
    tokens.invalidate_all_tokens(locked, tokens.REVOKED_BY_RESET)
    MfaRecoveryCode.objects.filter(user_id=locked.pk).delete()
    MfaCredential.objects.filter(user_id=locked.pk).delete()
    emit("mfa.admin_reset", user=locked, actor=actor, payload={"reason": reason})


def _replace_recovery_codes(user: User) -> list[str]:
    """Delete the old set and create a new one. Call inside atomic() with the user locked."""
    MfaRecoveryCode.objects.filter(user_id=user.pk).delete()
    codes: list[str] = []
    now = _now()
    for _i in range(int(settings.MFA_RECOVERY_CODE_COUNT)):
        code = _new_recovery_code()
        salt = secrets.token_hex(16)
        MfaRecoveryCode.objects.create(
            user=user,
            salt=salt,
            code_hash=_hash_recovery(salt, _normal_recovery(code)),
            created_at=now,
        )
        codes.append(code)
    return codes


def regenerate_recovery_codes(user: User) -> list[str]:
    """A new set of recovery codes; the old set stops working at once. Needs fresh MFA (the
    caller enforces step-up). Audited."""
    with transaction.atomic():
        locked = _lock_user(user)
        if not is_enabled(locked):
            raise MfaNotEnabled("MFA is not enabled")
        codes = _replace_recovery_codes(locked)
        emit(
            "mfa.recovery_codes_regenerated",
            user=locked,
            actor=locked,
            payload={"codes_issued": len(codes)},
        )
    return codes


def disable(user: User) -> None:
    """Turn MFA off. Refused where policy requires it. The caller enforces fresh MFA. Also
    erases the step-up stamps of the user's logins, so a later re-enrolment starts clean."""
    with transaction.atomic():
        locked = _lock_user(user)
        if not is_enabled(locked):
            raise MfaNotEnabled("MFA is not enabled")
        if policy_for(locked).required:
            raise MfaRequiredByPolicy("MFA is required for this account")
        MfaRecoveryCode.objects.filter(user_id=locked.pk).delete()
        MfaCredential.objects.filter(user_id=locked.pk).delete()
        tokens.clear_mfa_stamps(locked)
        emit("mfa.disabled", user=locked, actor=locked)


# ---- challenge (between password and second factor) -----------------------------------------


def issue_challenge(user: User, purpose: str) -> tuple[str, int]:
    """(signed challenge token, seconds it lives). Audited."""
    now = _now()
    expires = now + timedelta(seconds=int(settings.MFA_CHALLENGE_SECONDS))
    jti = secrets.token_hex(16)
    with transaction.atomic():
        MfaChallenge.objects.create(
            jti=jti, user=user, purpose=purpose, issued_at=now, expires_at=expires
        )
        _purge_challenges(now)
        emit("mfa.challenge_issued", user=user, actor=None, payload={"purpose": purpose})
    token = tokens.encode_token(user.pk, jti, tokens.MFA_CHALLENGE, now, expires)
    return token, int(settings.MFA_CHALLENGE_SECONDS)


def _purge_challenges(now: datetime) -> None:
    ids = list(
        MfaChallenge.objects.filter(expires_at__lt=now - _PURGE_AFTER).values_list("pk", flat=True)[
            :_PURGE_BATCH
        ]
    )
    if ids:
        MfaChallenge.objects.filter(pk__in=ids).delete()


def resolve_challenge(token: str, purpose: str) -> tuple[User, MfaChallenge]:
    """The user and record behind a challenge token of `purpose`, or MfaChallengeError.

    Refuses: a bad signature or type (an access token is not a challenge), an unknown, expired
    or already used record, the other purpose, a deactivated user, a token older than the
    user's cut-off (password change or logout everywhere).
    """
    try:
        claims = tokens.decode_token(token, tokens.MFA_CHALLENGE)
        user = tokens.load_token_user(claims)
    except tokens.TokenRejected as exc:
        raise MfaChallengeError(
            "mfa_challenge_expired" if exc.code == "token_expired" else "mfa_challenge_invalid"
        ) from exc
    record = MfaChallenge.objects.filter(jti=claims.jti, user_id=user.pk).first()
    if (
        record is None
        or record.purpose != purpose
        or record.consumed_at is not None
        or record.expires_at <= _now()
    ):
        raise MfaChallengeError("mfa_challenge_invalid")
    return user, record


def consume_challenge(record: MfaChallenge) -> None:
    """Single use: exactly one caller wins. Call inside the transaction that completes the login."""
    won = MfaChallenge.objects.filter(pk=record.pk, consumed_at__isnull=True).update(
        consumed_at=_now()
    )
    if won != 1:
        raise MfaChallengeError("mfa_challenge_invalid")


# ---- step-up ---------------------------------------------------------------------------------


def stamp_current_login(user: User, jti: str) -> None:
    """Record 'MFA proven now' on the login behind access-token `jti` (inside atomic())."""
    won = RefreshTokenRecord.objects.filter(
        jti=jti, user_id=user.pk, revoked_at__isnull=True
    ).update(mfa_verified_at=_now())
    if won != 1:
        raise MfaAccountUnavailable("the login behind this token is no longer active")


def default_window_minutes() -> float:
    return float(settings.MFA_STEP_UP_MAX_AGE_MINUTES)


def has_fresh_mfa(user: User, jti: str, max_age_minutes: float | None = None) -> bool:
    """True when this login family proved MFA within the window AND the user has MFA enabled.

    Fails closed: a missing or revoked record, no enabled credential, no stamp, or a stamp in
    the future all give False.
    """
    window = default_window_minutes() if max_age_minutes is None else max_age_minutes
    record = RefreshTokenRecord.objects.filter(
        jti=jti, user_id=user.pk, revoked_at__isnull=True
    ).first()
    if record is None or not is_enabled(user):
        return False
    latest = RefreshTokenRecord.objects.filter(
        family_id=record.family_id, user_id=user.pk, revoked_at__isnull=True
    ).aggregate(latest=Max("mfa_verified_at"))["latest"]
    if latest is None:
        return False
    age: timedelta = _now() - latest
    return timedelta(0) <= age <= timedelta(minutes=window)


def requires_mfa_proof(user: User) -> bool:
    """True when a session of `user` must carry an MFA proof: MFA is enabled, or required now."""
    return is_enabled(user) or policy_for(user).required


# ---- login hook ------------------------------------------------------------------------------


def post_password_hook(request: Request, user: User) -> None:
    """Registered in settings.AUTH_POST_PASSWORD_HOOKS. Stops the login before any token exists
    when a second factor is needed; returns normally only for a user who needs none."""
    if is_enabled(user):
        purpose = MfaChallenge.VERIFY
    elif policy_for(user).required:
        purpose = MfaChallenge.ENROLL
    else:
        return
    token, lifetime = issue_challenge(user, purpose)
    if purpose == MfaChallenge.VERIFY:
        raise AuthApiError(
            "mfa_required",
            _("A verification code is required to finish signing in."),
            status_code=401,
            extra={"challenge": token, "expires_in": lifetime},
            headers=NO_STORE,
        )
    raise AuthApiError(
        "mfa_enrollment_required",
        _("Your account must set up two-factor authentication before signing in."),
        status_code=401,
        extra={"challenge": token, "expires_in": lifetime},
        headers=NO_STORE,
    )


# ---- key rotation ----------------------------------------------------------------------------


def reencrypt_all(*, dry_run: bool = False) -> int:
    """Move every stored secret (an unconfirmed replacement included) to the active encryption
    key. Returns how many were (or, in a
    dry run, would be) moved. A dry run opens every row that is not on the active key, so a
    missing old key or a tampered row fails loudly, but it writes nothing.

    Run after adding a new MFA_ENCRYPTION_KEY (the old one in MFA_PREVIOUS_ENCRYPTION_KEYS);
    drop the old key only when this returns 0. Audited once (a platform event with the count).
    """
    active = mfa_crypto.active_key_id()
    moved = 0
    with transaction.atomic():
        for credential in MfaCredential.objects.select_for_update().exclude(
            key_id=active, replacement_key_id__in=["", active]
        ):
            for key_field, secret_field in (
                ("key_id", "secret_encrypted"),
                ("replacement_key_id", "replacement_secret_encrypted"),
            ):
                stored_key = getattr(credential, key_field)
                if stored_key in ("", active):
                    continue
                plain = mfa_crypto.open_sealed(
                    stored_key, getattr(credential, secret_field), credential.user_id
                )
                moved += 1
                if dry_run:
                    continue
                key_id, sealed = mfa_crypto.seal(plain, credential.user_id)
                MfaCredential.objects.filter(pk=credential.pk).update(
                    **{key_field: key_id, secret_field: sealed}
                )
        if moved and not dry_run:
            record_platform_event(
                event_type="mfa.secrets_reencrypted", actor=None, payload={"count": moved}
            )
    return moved
