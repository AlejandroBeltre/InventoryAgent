"""S2-01: the hand-written HS256 JWT codec is strict (algorithm pinned, exact claims)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

import pytest
from accounts import jwt

KEY = b"k" * 40
KEYS = {"k1": KEY}
NOW = 1_800_000_000.0


def claims(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sub": "7",
        "jti": "abc",
        "iat": NOW,
        "exp": NOW + 600,
        "type": "access",
        "iss": "iss",
        "aud": "aud",
    }
    base.update(over)
    return base


def make(c: dict[str, Any] | None = None) -> str:
    return jwt.encode(c or claims(), key_id="k1", key=KEY)


def decode(token: str, **over: Any) -> jwt.Claims:
    args: dict[str, Any] = {
        "keys": KEYS,
        "issuer": "iss",
        "audience": "aud",
        "expected_type": "access",
        "now": NOW,
    }
    args.update(over)
    return jwt.decode(token, **args)


def b64(obj: Any) -> str:
    raw = obj if isinstance(obj, bytes) else json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forge(header: dict[str, Any], payload: dict[str, Any], key: bytes = KEY) -> str:
    """A correctly SIGNED token with an arbitrary header (to prove the header is policed)."""
    signing_input = f"{b64(header)}.{b64(payload)}"
    sig = hmac.new(key, signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{b64(sig)}"


def code_of(token: str, **over: Any) -> str:
    with pytest.raises(jwt.TokenError) as info:
        decode(token, **over)
    return info.value.code


def test_round_trip() -> None:
    got = decode(make())
    assert (got.sub, got.jti, got.type, got.iss, got.aud) == ("7", "abc", "access", "iss", "aud")


def test_header_is_exactly_alg_typ_kid() -> None:
    header = json.loads(base64.urlsafe_b64decode(make().split(".")[0] + "=="))
    assert header == {"alg": "HS256", "typ": "JWT", "kid": "k1"}


@pytest.mark.parametrize("alg", ["none", "None", "HS384", "HS512", "RS256", "ES256", "hs256", ""])
def test_any_other_algorithm_is_refused_even_when_signed(alg: str) -> None:
    token = forge({"alg": alg, "typ": "JWT", "kid": "k1"}, claims())
    assert code_of(token) == "algorithm"


def test_unsigned_none_token_is_refused() -> None:
    token = f"{b64({'alg': 'none', 'typ': 'JWT', 'kid': 'k1'})}.{b64(claims())}."
    assert code_of(token) == "malformed"  # empty signature segment
    token = f"{b64({'alg': 'none', 'typ': 'JWT', 'kid': 'k1'})}.{b64(claims())}.AAAA"
    assert code_of(token) == "algorithm"


@pytest.mark.parametrize("extra", [{"jku": "http://x"}, {"jwk": {}}, {"x5u": "u"}, {"crit": []}])
def test_extra_header_fields_are_refused(extra: dict[str, Any]) -> None:
    token = forge({"alg": "HS256", "typ": "JWT", "kid": "k1", **extra}, claims())
    assert code_of(token) == "algorithm"


def test_missing_kid_and_unknown_kid() -> None:
    assert code_of(forge({"alg": "HS256", "typ": "JWT"}, claims())) == "algorithm"
    assert code_of(forge({"alg": "HS256", "typ": "JWT", "kid": "zz"}, claims())) == "unknown_key"
    assert code_of(forge({"alg": "HS256", "typ": "JWT", "kid": 5}, claims())) == "unknown_key"


def test_wrong_key_and_tampering_are_refused() -> None:
    other = forge({"alg": "HS256", "typ": "JWT", "kid": "k1"}, claims(), key=b"z" * 40)
    assert code_of(other) == "signature"
    head, body, sig = make().split(".")
    forged_body = b64(claims(sub="1"))
    assert code_of(f"{head}.{forged_body}.{sig}") == "signature"
    assert code_of(f"{head}.{body}.{sig[:-2]}AA") == "signature"


@pytest.mark.parametrize(
    "token",
    ["", "a", "a.b", "a.b.c.d", "..", "a..c", "a.b.c=", "a b.c.d", "é.é.é", "a.b.c\n", "x" * 5000],
)
def test_malformed_tokens(token: str) -> None:
    assert code_of(token) == "malformed"


def test_padding_and_alphabet_are_strict() -> None:
    head, body, sig = make().split(".")
    assert code_of(f"{head}=.{body}.{sig}") == "malformed"
    assert code_of(f"{head}+.{body}.{sig}") == "malformed"


def test_payload_must_be_a_json_object() -> None:
    signing = f"{b64({'alg': 'HS256', 'typ': 'JWT', 'kid': 'k1'})}.{b64([1])}"
    sig = b64(hmac.new(KEY, signing.encode(), hashlib.sha256).digest())
    assert code_of(f"{signing}.{sig}") == "malformed"


@pytest.mark.parametrize("name", ["tenant", "tenant_id", "role", "permissions", "is_staff", "x"])
def test_any_extra_claim_is_refused_even_when_signed(name: str) -> None:
    token = forge({"alg": "HS256", "typ": "JWT", "kid": "k1"}, claims(**{name: "admin"}))
    assert code_of(token) == "claims"


@pytest.mark.parametrize("name", ["sub", "jti", "iat", "exp", "type", "iss", "aud"])
def test_every_required_claim_is_required(name: str) -> None:
    payload = claims()
    del payload[name]
    assert code_of(forge({"alg": "HS256", "typ": "JWT", "kid": "k1"}, payload)) == "claims"


@pytest.mark.parametrize(
    "over",
    [{"exp": True}, {"iat": "1"}, {"exp": None}, {"sub": 7}, {"jti": ""}, {"nbf": "0"}],
)
def test_claim_types_are_checked(over: dict[str, Any]) -> None:
    token = forge({"alg": "HS256", "typ": "JWT", "kid": "k1"}, claims(**over))
    assert code_of(token) == "claims"


def test_issuer_audience_and_type_are_compared_exactly() -> None:
    assert code_of(make(claims(iss="other"))) == "issuer"
    assert code_of(make(claims(aud="other"))) == "audience"
    assert code_of(make(claims(type="refresh"))) == "type"
    assert code_of(make(), expected_type="refresh") == "type"


def test_expiry_leeway_nbf_and_future_iat() -> None:
    token = make()
    assert decode(token, now=NOW + 600 + 4.9, leeway=5)  # inside leeway
    assert code_of(token, now=NOW + 600 + 5, leeway=5) == "expired"
    assert code_of(token, now=NOW + 10_000) == "expired"
    nbf = forge({"alg": "HS256", "typ": "JWT", "kid": "k1"}, claims(nbf=NOW + 100))
    assert code_of(nbf) == "not_yet_valid"
    assert decode(nbf, now=NOW + 100)
    assert code_of(make(claims(iat=NOW + 100))) == "not_yet_valid"


def test_key_rotation_old_key_verifies_new_key_signs() -> None:
    old = jwt.encode(claims(), key_id="k0", key=b"o" * 40)
    keys = {"k0": b"o" * 40, "k1": KEY}
    assert jwt.decode(old, keys=keys, issuer="iss", audience="aud", expected_type="access", now=NOW)
    assert code_of(old) == "unknown_key"  # once k0 is removed from the verify set


def test_encode_refuses_claims_outside_the_fixed_set() -> None:
    with pytest.raises(ValueError):
        jwt.encode(claims(tenant="a"), key_id="k1", key=KEY)
    payload = claims()
    del payload["jti"]
    with pytest.raises(ValueError):
        jwt.encode(payload, key_id="k1", key=KEY)
