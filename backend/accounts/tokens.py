"""Issue, verify, rotate and revoke JWT access and refresh tokens (S2-01).

Model of trust:

* A token proves only WHO (`sub`, the user id) and that the token was issued by us and is
  not revoked. It carries no tenant, role or permission. On every request the user, the
  membership, the role and the tenant are read from the database through
  `User.get_active_tenant()` / `get_active_membership()`, so deactivating a user,
  membership or tenant, or demoting a role, takes effect on the next request.
* Access token (default 10 minutes, `Authorization: Bearer`). Refresh token (default 8
  hours, HttpOnly cookie). Both are signed JWTs (accounts.jwt) and share the `jti` of one
  RefreshTokenRecord, so revoking the record ends both at once.
* Refresh ROTATES on every use. Presenting a token that was already rotated, or revoked,
  is REUSE: the whole family is revoked and `token_reuse_detected` is returned.
* `User.token_valid_after` cuts off every token issued before it (password change or
  reset, log out everywhere).

Nothing here is swallowed: callers receive typed exceptions and map them to responses.
Revocations are written in their own transaction BEFORE the exception is raised, so they
persist even though the request fails.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from . import jwt
from .models import RefreshTokenRecord, User

ACCESS = "access"
REFRESH = "refresh"
MFA_CHALLENGE = (
    "mfa_challenge"  # S2-02: reaches only the MFA endpoints, never `authenticate_access`
)
REVOKED_BY_ENROLMENT = "mfa_enrolled"  # revoked_reason written when enrolment ends other logins
REVOKED_BY_REPLACEMENT = "mfa_replaced"  # S2-26: a new authenticator ended the other logins
REVOKED_BY_RESET = "mfa_reset"  # S2-26: an administrator reset the user's MFA
REVOKED_BY_ROLE = "mfa_role_granted"  # S2-26: the new role needs MFA and the user has none
_ENDED_BY_MFA = frozenset(
    {REVOKED_BY_ENROLMENT, REVOKED_BY_REPLACEMENT, REVOKED_BY_RESET, REVOKED_BY_ROLE}
)
_PURGE_BATCH = 100
_PURGE_AFTER = timedelta(days=1)


class TokenRejected(Exception):
    """A presented token is not acceptable. `code` is the public error code."""

    def __init__(self, code: str, *, user: User | None = None, newly_revoked: int = 0) -> None:
        super().__init__(code)
        self.code = code
        self.user = user  # set when the (reused) token identified a user, for the audit event
        # Reuse only: how many live tokens of the family this call revoked. Zero when the
        # family was already dead, so a stale client replaying a token does not spam the log.
        self.newly_revoked = newly_revoked


@dataclass(frozen=True)
class TokenPair:
    access: str
    refresh: str
    access_expires_at: datetime
    refresh_expires_at: datetime
    family_id: str


def _now() -> datetime:
    """The clock for every token decision (tests replace it)."""
    return timezone.now()


def _signing_key() -> bytes:
    key = str(settings.JWT_SIGNING_KEY)
    if not key:
        raise ImproperlyConfigured("JWT_SIGNING_KEY is not set")
    return key.encode()


def _keys() -> dict[str, bytes]:
    active = _signing_key().decode()
    keys = {str(k): str(v).encode() for k, v in settings.JWT_PREVIOUS_SIGNING_KEYS.items()}
    keys[str(settings.JWT_SIGNING_KEY_ID)] = active.encode()
    return keys


def _encode(user_id: int, jti: str, kind: str, now: datetime, expires: datetime) -> str:
    claims = {
        "sub": str(user_id),
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
        "type": kind,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
    }
    return jwt.encode(claims, key_id=str(settings.JWT_SIGNING_KEY_ID), key=_signing_key())


def _decode(token: str, kind: str) -> jwt.Claims:
    try:
        return jwt.decode(
            token,
            keys=_keys(),
            issuer=str(settings.JWT_ISSUER),
            audience=str(settings.JWT_AUDIENCE),
            expected_type=kind,
            now=_now().timestamp(),
            leeway=float(settings.JWT_LEEWAY_SECONDS),
        )
    except jwt.TokenError as exc:
        raise TokenRejected("token_expired" if exc.code == "expired" else "token_invalid") from exc


def encode_token(user_id: int, jti: str, kind: str, now: datetime, expires: datetime) -> str:
    """Sign a token of `kind` with the fixed claim set (used by accounts.mfa for challenges)."""
    return _encode(user_id, jti, kind, now, expires)


def decode_token(token: str, kind: str) -> jwt.Claims:
    """Verify a token of exactly `kind`; raises TokenRejected."""
    return _decode(token, kind)


def load_token_user(claims: jwt.Claims) -> User:
    """The active user a verified token names, honouring the `token_valid_after` cut-off."""
    return _load_user(claims)


def _purge_old(now: datetime) -> None:
    ids = list(
        RefreshTokenRecord.objects.filter(expires_at__lt=now - _PURGE_AFTER).values_list(
            "pk", flat=True
        )[:_PURGE_BATCH]
    )
    if ids:
        RefreshTokenRecord.objects.filter(pk__in=ids).delete()


def issue_token_pair(
    user: User,
    *,
    family_id: str | None = None,
    family_started_at: datetime | None = None,
    mfa_verified_at: datetime | None = None,
) -> TokenPair:
    """Create a record and sign an access and a refresh token for it.

    Call inside the transaction of the change that justifies it (login, rotation), so a
    failure after issuing rolls the record back and the tokens are never delivered.
    """
    if not user.is_active or user.pk is None:
        raise ValueError("tokens are only issued to a saved, active user")
    now = _now()
    started = family_started_at or now
    family = family_id or secrets.token_hex(16)
    refresh_expires = min(
        now + timedelta(seconds=int(settings.JWT_REFRESH_SECONDS)),
        started + timedelta(seconds=int(settings.JWT_REFRESH_FAMILY_MAX_SECONDS)),
    )
    if refresh_expires <= now:
        raise ValueError("the token family has reached its absolute lifetime")
    access_expires = min(now + timedelta(seconds=int(settings.JWT_ACCESS_SECONDS)), refresh_expires)
    jti = secrets.token_hex(16)
    RefreshTokenRecord.objects.create(
        jti=jti,
        family_id=family,
        user=user,
        issued_at=now,
        expires_at=refresh_expires,
        family_started_at=started,
        mfa_verified_at=mfa_verified_at,
    )
    _purge_old(now)
    return TokenPair(
        access=_encode(user.pk, jti, ACCESS, now, access_expires),
        refresh=_encode(user.pk, jti, REFRESH, now, refresh_expires),
        access_expires_at=access_expires,
        refresh_expires_at=refresh_expires,
        family_id=family,
    )


def _load_user(claims: jwt.Claims) -> User:
    if not claims.sub.isdigit():
        raise TokenRejected("token_invalid")
    user = User.objects.filter(pk=int(claims.sub), is_active=True).first()
    if user is None:
        raise TokenRejected("token_invalid")
    if user.token_valid_after is not None and claims.iat < int(user.token_valid_after.timestamp()):
        raise TokenRejected("token_invalid")
    return user


def authenticate_access(token: str) -> tuple[User, jwt.Claims]:
    """Resolve an access token to its user, or raise TokenRejected. Two DB reads."""
    claims = _decode(token, ACCESS)
    record = RefreshTokenRecord.objects.filter(jti=claims.jti).first()
    if record is None or record.revoked_at is not None or str(record.user_id) != claims.sub:
        raise TokenRejected("token_invalid")
    return _load_user(claims), claims


def _lock_rows(**filters: object) -> None:
    """Lock the matching rows (a separate statement, so the UPDATE that follows takes a fresh
    snapshot and also sees rows a concurrent transaction inserted while we waited). Closes the
    logout-versus-refresh race (S2-01 review F8). A no-op on SQLite."""
    list(RefreshTokenRecord.objects.select_for_update().filter(**filters).values_list("pk"))


def revoke_family(family_id: str, reason: str) -> int:
    with transaction.atomic():
        _lock_rows(family_id=family_id)
        return RefreshTokenRecord.objects.filter(
            family_id=family_id, revoked_at__isnull=True
        ).update(revoked_at=_now(), revoked_reason=reason)


def revoke_all_for_user(user: User, reason: str) -> int:
    with transaction.atomic():
        _lock_rows(user_id=user.pk)
        return RefreshTokenRecord.objects.filter(user_id=user.pk, revoked_at__isnull=True).update(
            revoked_at=_now(), revoked_reason=reason
        )


def revoke_other_families(user: User, keep_family: str, reason: str) -> int:
    """Revoke every live login of `user` except `keep_family` (enrolment ends other sessions)."""
    with transaction.atomic():
        _lock_rows(user_id=user.pk)
        return (
            RefreshTokenRecord.objects.filter(user_id=user.pk, revoked_at__isnull=True)
            .exclude(family_id=keep_family)
            .update(revoked_at=_now(), revoked_reason=reason)
        )


def clear_mfa_stamps(user: User) -> int:
    """Erase the MFA proof stamp of every login of `user` (MFA was turned off).

    Locks the token rows in a separate statement first (S2-20), like the revocations, so the
    UPDATE also sees a record a concurrent refresh inserted while we waited; otherwise that
    new record would keep a stale stamp. Call inside the transaction with the user row locked
    (accounts.locking order: user row, then token rows)."""
    _lock_rows(user_id=user.pk)
    return RefreshTokenRecord.objects.filter(user_id=user.pk).update(mfa_verified_at=None)


def invalidate_all_tokens(user: User, reason: str) -> None:
    """Cut off every token of `user`: set the cut-off time and revoke every family.

    Call inside the transaction of the change (password change or reset, logout-all).
    """
    now = _now()
    User.objects.filter(pk=user.pk).update(token_valid_after=now)
    user.token_valid_after = now
    revoke_all_for_user(user, reason)


def is_live_login(user: User, jti: str) -> bool:
    """True while the login behind access-token `jti` is not revoked. Ask with the user row
    locked to be sure that no reset or enrolment has ended it since the request began."""
    return RefreshTokenRecord.objects.filter(
        jti=jti, user_id=user.pk, revoked_at__isnull=True
    ).exists()


def family_of_access(jti: str) -> str | None:
    record = RefreshTokenRecord.objects.filter(jti=jti).first()
    return record.family_id if record is not None else None


def rotate_refresh(token: str) -> tuple[User, TokenPair]:
    """Exchange a refresh token for a new pair (rotation) or raise TokenRejected.

    Reuse (the token was already rotated or revoked) revokes the whole family first, in
    its own committed transaction, and then raises `token_reuse_detected`.
    """
    claims = _decode(token, REFRESH)
    record = RefreshTokenRecord.objects.filter(jti=claims.jti).first()
    if record is None or str(record.user_id) != claims.sub:
        raise TokenRejected("token_invalid")
    user = _load_user(claims)
    now = _now()
    if _ended_by_enrolment(record):
        # S2-20: the live token of a family that enrolment ended on purpose. Not a replay (it
        # was never rotated), so no reuse alarm. A ROTATED token of such a family still counts
        # as reuse below.
        raise TokenRejected("token_revoked", user=user)
    if record.rotated_at is not None or record.revoked_at is not None:
        raise _reuse(record, user)
    family_end = record.family_started_at + timedelta(
        seconds=int(settings.JWT_REFRESH_FAMILY_MAX_SECONDS)
    )
    if record.expires_at <= now or family_end <= now:
        raise TokenRejected("token_expired")
    from . import mfa  # local: accounts.mfa imports this module

    with transaction.atomic():
        _lock_rows(family_id=record.family_id)  # serialises with logout and other refreshes
        # S2-20: the proof stamp is read AFTER the lock, so a concurrent `mfa.disable` (which
        # clears stamps under the same row locks) cannot leave a stale stamp on the new record.
        stamp = RefreshTokenRecord.objects.filter(
            family_id=record.family_id, revoked_at__isnull=True
        ).aggregate(latest=Max("mfa_verified_at"))["latest"]
        if stamp is None and mfa.requires_mfa_proof(user):
            # S2-02 review F2: this login never proved a second factor but one is needed now
            # (enabled, or required by role or tenant policy since it started). Nothing is
            # revoked: the client signs in again, which goes through the MFA step.
            raise TokenRejected("mfa_required_relogin", user=user)
        won = RefreshTokenRecord.objects.filter(
            pk=record.pk, rotated_at__isnull=True, revoked_at__isnull=True
        ).update(rotated_at=now)
        pair = (
            issue_token_pair(
                user,
                family_id=record.family_id,
                family_started_at=record.family_started_at,
                mfa_verified_at=stamp,  # the proof travels with the family through rotation
            )
            if won == 1
            else None
        )
    if pair is None:
        # Lost the conditional UPDATE: a concurrent use of this token (reuse) or a concurrent
        # revocation. Re-read to tell enrolment ending the session on purpose from a replay.
        current = RefreshTokenRecord.objects.filter(pk=record.pk).first()
        if current is not None and _ended_by_enrolment(current):
            raise TokenRejected("token_revoked", user=user)
        raise _reuse(record, user)
    return user, pair


def _ended_by_enrolment(record: RefreshTokenRecord) -> bool:
    """True for a never-rotated token whose family an MFA change ended on purpose."""
    return (
        record.rotated_at is None
        and record.revoked_at is not None
        and record.revoked_reason in _ENDED_BY_MFA
    )


def _reuse(record: RefreshTokenRecord, user: User) -> TokenRejected:
    revoked = revoke_family(record.family_id, "reuse_detected")
    return TokenRejected("token_reuse_detected", user=user, newly_revoked=revoked)
