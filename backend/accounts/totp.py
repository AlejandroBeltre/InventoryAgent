"""RFC 6238 time-based one-time passwords, standard library only (S2-02).

SHA-1, 6 digits, 30 second step: the parameters every authenticator app supports by
default. HOTP is RFC 4226 (HMAC then dynamic truncation); TOTP is HOTP over the time step
`floor(unix_time / period)`. Pure functions: no Django, no clock (callers pass `now`), no
state. Replay protection (a step may be accepted once) is the caller's job: `match_step`
returns WHICH step matched, so the caller can store it and refuse anything not newer.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote

DIGITS = 6
PERIOD = 30
DRIFT_STEPS = 1  # one step each side of "now"
SECRET_BYTES = 20  # 160 bits, the RFC 4226 recommended length


def generate_secret() -> str:
    """A new random secret, base32 without padding (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    padded = secret + "=" * (-len(secret) % 8)
    return base64.b32decode(padded, casefold=False)


def hotp(key: bytes, counter: int, digits: int = DIGITS) -> str:
    """RFC 4226 HOTP value for `counter`, zero-padded to `digits`."""
    if counter < 0:
        raise ValueError("counter must not be negative")
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def step_for(now: float, period: int = PERIOD) -> int:
    return int(now // period)


def totp_at(secret: str, now: float, digits: int = DIGITS, period: int = PERIOD) -> str:
    return hotp(_decode_secret(secret), step_for(now, period), digits)


def match_step(
    secret: str, code: str, now: float, *, drift: int = DRIFT_STEPS, digits: int = DIGITS
) -> int | None:
    """The time step whose code equals `code` within the drift window, else None.

    Every step in the window is compared (constant time, no early exit), and when more than
    one step matches (a 1-in-a-million coincidence) the newest wins.
    """
    if len(code) != digits or not code.isascii() or not code.isdigit():
        return None
    key = _decode_secret(secret)
    current = step_for(now)
    matched: int | None = None
    for step in range(current - drift, current + drift + 1):
        if step < 0:
            continue
        if hmac.compare_digest(hotp(key, step, digits), code):
            matched = step if matched is None else max(matched, step)
    return matched


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    """The otpauth:// URI an authenticator app reads (the frontend renders it as a QR code)."""
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={DIGITS}&period={PERIOD}"
    )
