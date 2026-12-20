"""Minimal HS256 JSON Web Token encoder and strict decoder (no third-party dependency).

Why hand-written: the project needs exactly one algorithm (HMAC-SHA256), one key family
and a fixed claim set, which is about 100 lines of standard library (hmac, hashlib,
base64, json). A general JWT library brings algorithm negotiation, JWK handling and
options that this project must keep switched off. If the human prefers a vetted library
(PyJWT, MIT, or djangorestframework-simplejwt, MIT) this module is the single seam to
replace; the strictness tests in tests/test_jwt.py apply unchanged.

Strictness (each is tested):

* The header must be exactly {alg: HS256, typ: JWT, kid: <known key id>} and nothing else:
  `none`, any other algorithm, `jku`, `jwk`, `x5u`, `crit`, ... are refused. The algorithm is
  never read from the token to choose a verifier: there is only one verifier.
* Signature compared in constant time, BEFORE the payload is parsed as JSON.
* Base64url with no padding and no other alphabet; size capped (4 KiB).
* Claims are an exact set. Required: sub, jti, iat, exp, type, iss, aud. `nbf` is honoured
  if present. Any other claim is refused (a tenant, role or permission claim can never
  be smuggled in and trusted). Types are checked, bools are not numbers.
* iss and aud are compared exactly; exp, nbf and iat are checked with a small leeway.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any

MAX_TOKEN_BYTES = 4096
ALGORITHM = "HS256"
REQUIRED_CLAIMS = frozenset({"sub", "jti", "iat", "exp", "type", "iss", "aud"})
ALLOWED_CLAIMS = REQUIRED_CLAIMS | {"nbf"}
_B64URL = re.compile(r"[A-Za-z0-9_-]+")


class TokenError(Exception):
    """The token is not acceptable. `code` is a stable machine-readable reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Claims:
    sub: str
    jti: str
    iat: float
    exp: float
    type: str
    iss: str
    aud: str


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    if not _B64URL.fullmatch(text):
        raise TokenError("malformed")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise TokenError("malformed") from exc


def _sign(key: bytes, signing_input: bytes) -> bytes:
    return hmac.new(key, signing_input, hashlib.sha256).digest()


def encode(claims: dict[str, Any], *, key_id: str, key: bytes) -> str:
    """Sign `claims`. Refuses anything outside the allowed claim set (programming error)."""
    unknown = set(claims) - ALLOWED_CLAIMS
    missing = REQUIRED_CLAIMS - set(claims)
    if unknown or missing:
        raise ValueError(
            f"claims must be the fixed set; unknown={sorted(unknown)} missing={sorted(missing)}"
        )
    header = {"alg": ALGORITHM, "typ": "JWT", "kid": key_id}
    head = _b64e(json.dumps(header, separators=(",", ":"), sort_keys=True).encode())
    body = _b64e(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    signing_input = f"{head}.{body}".encode("ascii")
    return f"{head}.{body}.{_b64e(_sign(key, signing_input))}"


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def decode(
    token: str,
    *,
    keys: dict[str, bytes],
    issuer: str,
    audience: str,
    expected_type: str,
    now: float,
    leeway: float = 5.0,
) -> Claims:
    """Verify and parse. Raises TokenError(code): malformed, algorithm, unknown_key,
    signature, claims, issuer, audience, type, expired, not_yet_valid."""
    if not isinstance(token, str) or len(token.encode("utf-8", "replace")) > MAX_TOKEN_BYTES:
        raise TokenError("malformed")
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise TokenError("malformed")
    head_b64, body_b64, sig_b64 = parts
    try:
        header = json.loads(_b64d(head_b64))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TokenError("malformed") from exc
    if not isinstance(header, dict):
        raise TokenError("malformed")
    if set(header) != {"alg", "typ", "kid"} or header["typ"] != "JWT":
        raise TokenError("algorithm")
    if header["alg"] != ALGORITHM:
        raise TokenError("algorithm")
    kid = header["kid"]
    key = keys.get(kid) if isinstance(kid, str) else None
    if key is None:
        raise TokenError("unknown_key")
    expected = _sign(key, f"{head_b64}.{body_b64}".encode("ascii"))
    if not hmac.compare_digest(expected, _b64d(sig_b64)):
        raise TokenError("signature")
    try:
        payload = json.loads(_b64d(body_b64))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TokenError("malformed") from exc
    if not isinstance(payload, dict):
        raise TokenError("malformed")
    names = set(payload)
    if not REQUIRED_CLAIMS <= names or not names <= ALLOWED_CLAIMS:
        raise TokenError("claims")
    strings = ("sub", "jti", "type", "iss", "aud")
    if not all(isinstance(payload[n], str) and payload[n] for n in strings):
        raise TokenError("claims")
    if not (_is_number(payload["iat"]) and _is_number(payload["exp"])):
        raise TokenError("claims")
    if "nbf" in payload and not _is_number(payload["nbf"]):
        raise TokenError("claims")
    if payload["iss"] != issuer:
        raise TokenError("issuer")
    if payload["aud"] != audience:
        raise TokenError("audience")
    if payload["type"] != expected_type:
        raise TokenError("type")
    if now >= payload["exp"] + leeway:
        raise TokenError("expired")
    if "nbf" in payload and now < payload["nbf"] - leeway:
        raise TokenError("not_yet_valid")
    if payload["iat"] > now + leeway:
        raise TokenError("not_yet_valid")
    return Claims(
        sub=payload["sub"],
        jti=payload["jti"],
        iat=float(payload["iat"]),
        exp=float(payload["exp"]),
        type=payload["type"],
        iss=payload["iss"],
        aud=payload["aud"],
    )
