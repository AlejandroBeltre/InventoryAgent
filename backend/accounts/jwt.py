"""The single seam between this project and the JWT library (PyJWT, MIT, pure Python).

PyJWT does the signing and the signature check (`PyJWS`, HS256 only). Everything that a
library does not do strictly enough is done here, so the rest of the code sees one small API
(`encode`, `decode`, `Claims`, `TokenError`) and one guarantee: `decode` raises `TokenError`
for EVERY bad input, never another exception type (a malformed Bearer token is a 401, never
a 500; S2-01 security review F1).

Order of work in `decode` (nothing is trusted before the signature check):

1. Size caps (whole token, header segment, payload segment) and a strict base64url alphabet,
   on all three segments, before anything is decoded.
2. The header is parsed (strict JSON, capped) only to pick the key id and to require EXACTLY
   {alg: HS256, typ: JWT, kid: <known key id>}. `none`, any other algorithm, `jku`, `jwk`,
   `x5u`, `crit` and any extra header field are refused. The algorithm list handed to PyJWT
   is the constant ["HS256"]; it is never taken from the token.
3. PyJWT verifies the signature (constant time) and returns the RAW payload bytes. This
   module parses them (PyJWT would not reject duplicate keys, NaN or Infinity).
4. Strict JSON: duplicate keys, NaN, Infinity and -Infinity are refused. Claims are an exact
   set (required: sub, jti, iat, exp, type, iss, aud; optional: nbf); extra claims are
   refused; iat, exp and nbf must be plain integers (no floats, no bools); the rest strings.
5. iss, aud and type are compared exactly. exp, nbf and iat are checked against an
   INJECTED clock (`now`) with a small leeway, so tests and the token service control time.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any

import jwt as pyjwt
from jwt.api_jws import PyJWS

MAX_TIME = 2**40  # about the year 36812: a sane upper bound for any NumericDate
MAX_TOKEN_BYTES = 4096
MAX_HEADER_CHARS = 256
MAX_PAYLOAD_CHARS = 2048
ALGORITHM = "HS256"
ALGORITHMS = ["HS256"]  # the only list ever given to the library
REQUIRED_CLAIMS = frozenset({"sub", "jti", "iat", "exp", "type", "iss", "aud"})
ALLOWED_CLAIMS = REQUIRED_CLAIMS | {"nbf"}
_B64URL = re.compile(r"[A-Za-z0-9_-]+")
_jws = PyJWS(algorithms=ALGORITHMS)


class TokenError(Exception):
    """The token is not acceptable. `code` is a stable machine-readable reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Claims:
    sub: str
    jti: str
    iat: int
    exp: int
    type: str
    iss: str
    aud: str


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed in a token")


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key in token JSON")
        result[key] = value
    return result


def _strict_json(raw: bytes) -> Any:
    """json.loads that refuses NaN, Infinity and duplicate keys. Callers catch the errors."""
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_refuse_duplicates,
        parse_constant=_refuse_constant,
    )


def _segment_bytes(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def encode(claims: dict[str, Any], *, key_id: str, key: bytes) -> str:
    """Sign `claims`. Refuses anything outside the allowed claim set (programming error)."""
    unknown = set(claims) - ALLOWED_CLAIMS
    missing = REQUIRED_CLAIMS - set(claims)
    if unknown or missing:
        raise ValueError(
            f"claims must be the fixed set; unknown={sorted(unknown)} missing={sorted(missing)}"
        )
    if not all(isinstance(claims[n], int) and not isinstance(claims[n], bool) for n in _TIMES):
        raise ValueError("iat and exp (and nbf) must be integers")
    payload = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    token: str = _jws.encode(
        payload, key, algorithm=ALGORITHM, headers={"kid": key_id, "typ": "JWT"}
    )
    return token


_TIMES = ("iat", "exp")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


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
    """Verify and parse. Raises TokenError(code) and nothing else: malformed, algorithm,
    unknown_key, signature, claims, issuer, audience, type, expired, not_yet_valid."""
    try:
        return _decode(token, keys, issuer, audience, expected_type, now, leeway)
    except TokenError:
        raise
    except (
        pyjwt.PyJWTError,
        ValueError,  # includes UnicodeError and json.JSONDecodeError
        RecursionError,
        OverflowError,
        TypeError,
        KeyError,
        AttributeError,
    ) as exc:
        raise TokenError("malformed") from exc


def _decode(
    token: str,
    keys: dict[str, bytes],
    issuer: str,
    audience: str,
    expected_type: str,
    now: float,
    leeway: float,
) -> Claims:
    if not isinstance(token, str) or len(token) > MAX_TOKEN_BYTES or not token.isascii():
        raise TokenError("malformed")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("malformed")
    head_b64, body_b64, sig_b64 = parts
    if (
        not (0 < len(head_b64) <= MAX_HEADER_CHARS)
        or not (0 < len(body_b64) <= MAX_PAYLOAD_CHARS)
        or not sig_b64
        or not all(_B64URL.fullmatch(p) for p in parts)
    ):
        raise TokenError("malformed")
    header = _strict_json(_segment_bytes(head_b64))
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
    try:
        raw_payload = _jws.decode(token, key, algorithms=ALGORITHMS)
    except pyjwt.InvalidSignatureError as exc:
        raise TokenError("signature") from exc
    payload = _strict_json(raw_payload)
    if not isinstance(payload, dict):
        raise TokenError("malformed")
    names = set(payload)
    if not REQUIRED_CLAIMS <= names or not names <= ALLOWED_CLAIMS:
        raise TokenError("claims")
    strings = ("sub", "jti", "type", "iss", "aud")
    if not all(isinstance(payload[n], str) and payload[n] for n in strings):
        raise TokenError("claims")
    times = ["iat", "exp", *(["nbf"] if "nbf" in payload else [])]
    if not all(_is_int(payload[n]) and 0 <= payload[n] < MAX_TIME for n in times):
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
        iat=payload["iat"],
        exp=payload["exp"],
        type=payload["type"],
        iss=payload["iss"],
        aud=payload["aud"],
    )
