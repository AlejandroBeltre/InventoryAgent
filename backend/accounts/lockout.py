"""Login lockout per (account, client network) plus an account-wide ceiling (S2-27).

Owner decision 2026-12-23 ("Bloquear por cuenta mas IPs"), replacing the S2-01 account-wide
lock that let anyone who knew an email keep that account locked (S2-01 review F6):

* PAIR (`login_pair`): `limit` failures of one account from one client network lock that
  account FOR THAT NETWORK for AUTH_LOCKOUT_SECONDS. An attacker locks only their own network;
  the owner of the account signs in from theirs.
* CEILING (`login_account`): a higher number of failures of one account across every network
  locks the account EVERYWHERE for AUTH_ACCOUNT_LOCKOUT_SECONDS, so a guess spread over many
  addresses is still stopped.
* A client network is `throttle.client_bucket`: the client address from the trusted-proxy rule
  (AUTH_TRUSTED_PROXY_COUNT, never a raw X-Forwarded-For), IPv6 counted by its /64.
* Wrong passwords and wrong MFA codes count the same way (both call `begin` and `fail`).
* The account key is the normalised email string, whether or not an account exists, so a
  known and an unknown email behave identically (no enumeration).
* Both counters are taken BEFORE the secret is checked (accounts.throttle), so parallel
  guesses each use a slot. The pair is taken first; when the pair refuses, the ceiling is not
  touched (a network that is already locked cannot push the account-wide count up); when the
  ceiling refuses, the pair slot is given back.
* The ceiling counts failures only: a correct password or code gives its ceiling slot back
  (`factor_ok`), it never clears failures made from other networks. A completed login clears
  the pair of that network (`succeeded`). A completed password reset clears the ceiling and
  every pair of the account (`clear_account`).

Like accounts.throttle, never call these inside `transaction.atomic()`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings

from . import throttle

PAIR = "login_pair"
ACCOUNT = "login_account"


@dataclass(frozen=True)
class Gate:
    """The outcome of `begin`. `verdict` is what to answer when not allowed."""

    verdict: throttle.Verdict
    pair_just_locked: bool = False
    account_just_locked: bool = False
    account_window: datetime | None = None  # the ceiling slot taken, for `factor_ok`

    @property
    def allowed(self) -> bool:
        return self.verdict.allowed


@dataclass(frozen=True)
class Failure:
    """The outcome of `fail`: whether either lock is now on, and which one this call set."""

    verdict: throttle.Verdict
    pair_just_locked: bool = False
    account_just_locked: bool = False


def pair_lockout() -> int:
    return int(settings.AUTH_LOCKOUT_SECONDS)


def account_lockout() -> int:
    return int(settings.AUTH_ACCOUNT_LOCKOUT_SECONDS)


def _pair_id(email: str, bucket: str) -> str:
    return f"{email}\x00{bucket}"


def begin(email: str, bucket: str) -> Gate:
    """Take a slot on the pair, then on the ceiling. Refused when either is locked or full."""
    pair_id = _pair_id(email, bucket)
    pair = throttle.attempt(PAIR, pair_id, lockout=pair_lockout(), subject=email)
    if not pair.allowed:
        return Gate(pair, pair_just_locked=pair.just_locked)
    account = throttle.attempt(ACCOUNT, email, lockout=account_lockout(), subject=email)
    if not account.allowed:
        throttle.refund(PAIR, pair_id, window_started_at=pair.window_started_at)
        return Gate(account, account_just_locked=account.just_locked)
    return Gate(account, account_window=account.window_started_at)


def fail(email: str, bucket: str) -> Failure:
    """After a wrong secret: lock the pair and/or the account when their attempts are used up."""
    pair = throttle.register_failure(PAIR, _pair_id(email, bucket), lockout=pair_lockout())
    account = throttle.register_failure(ACCOUNT, email, lockout=account_lockout())
    if not (pair.locked or account.locked):
        return Failure(throttle.Verdict(True))
    retry = max(
        pair.retry_after if pair.locked else 0, account.retry_after if account.locked else 0
    )
    return Failure(
        throttle.Verdict(
            False, retry, locked=True, just_locked=pair.just_locked or account.just_locked
        ),
        pair_just_locked=pair.just_locked,
        account_just_locked=account.just_locked,
    )


def factor_ok(email: str, gate: Gate) -> None:
    """A correct password or code: give its ceiling slot back (the ceiling counts failures)."""
    throttle.refund(ACCOUNT, email, window_started_at=gate.account_window)


def succeeded(email: str, bucket: str) -> None:
    """A completed login: forget the failures of this account from this network only."""
    throttle.clear(PAIR, _pair_id(email, bucket))


def clear_account(email: str) -> None:
    """A completed password reset: lift the ceiling and every per-network lock of the account."""
    throttle.clear(ACCOUNT, email)
    throttle.clear_subject(PAIR, email)
