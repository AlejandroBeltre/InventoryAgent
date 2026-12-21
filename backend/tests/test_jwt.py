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
NOW = 1_800_000_000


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
    [
        {"exp": True},
        {"iat": "1"},
        {"exp": None},
        {"sub": 7},
        {"jti": ""},
        {"nbf": "0"},
        {"exp": NOW + 600.5},  # non-integer
        {"iat": NOW + 0.0},  # a float, even a whole one
        {"nbf": NOW + 0.5},
        {"exp": -1},
        {"exp": 10**400},  # used to raise OverflowError (a 500)
        {"exp": 2**40},
    ],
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


# ---- S2-01 security review F1: every malformed input is a TokenError, never another error ----


def raw_signed(header_json: str, payload_json: str, key: bytes = KEY) -> str:
    signing_input = f"{b64(header_json.encode())}.{b64(payload_json.encode())}"
    sig = hmac.new(key, signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{b64(sig)}"


HEADER = '{"alg":"HS256","typ":"JWT","kid":"k1"}'


def test_f1_nested_brackets_in_the_header_are_malformed_not_a_recursion_error() -> None:
    nested = b64(b"[" * 2200)
    assert len(nested) <= 4096
    assert code_of(f"{nested}.{b64({})}.AAAA") == "malformed"
    assert code_of(f"{b64(b'[' * 150)}.{b64({})}.AAAA") == "malformed"  # under the cap too


def test_f1_non_ascii_in_the_body_segment_is_malformed_not_a_unicode_error() -> None:
    head = b64(json.loads(HEADER))
    assert code_of(f"{head}.é.AAAA") == "malformed"
    assert code_of(f"{head}.{b64({})}.é") == "malformed"
    assert code_of(f"é.{b64({})}.AAAA") == "malformed"


def test_f1_nested_brackets_in_a_signed_payload_are_malformed() -> None:
    assert code_of(raw_signed(HEADER, "[" * 700)) == "malformed"
    assert code_of(raw_signed(HEADER, "[" * 5000)) == "malformed"  # over the payload cap


def test_f1_huge_exponent_is_a_claims_error_not_an_overflow() -> None:
    payload = json.dumps(claims()).replace(str(NOW + 600), "1" + "0" * 400)
    assert code_of(raw_signed(HEADER, payload)) == "claims"


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_f1_nan_and_infinity_are_refused(constant: str) -> None:
    payload = json.dumps(claims()).replace(str(NOW + 600), constant)
    assert code_of(raw_signed(HEADER, payload)) == "malformed"


def test_f1_duplicate_json_keys_are_refused() -> None:
    dup = json.dumps(claims())[:-1] + ',"exp":' + str(NOW + 999999) + "}"
    assert code_of(raw_signed(HEADER, dup)) == "malformed"
    dup_header = '{"alg":"HS256","alg":"HS256","typ":"JWT","kid":"k1"}'
    assert code_of(raw_signed(dup_header, json.dumps(claims()))) == "malformed"


def test_f1_the_token_length_is_capped_before_any_parsing() -> None:
    assert code_of("a" * 4097) == "malformed"
    assert code_of(".".join(["a"] * 3000)) == "malformed"


def test_f1_fuzz_only_token_error_or_claims_ever_comes_out() -> None:
    import random

    rng = random.Random(20260920)  # noqa: S311 - a fixed seed, not security
    good = make()
    alphabet = 'abcXYZ019-_=.+/ \n\x00é[]{}",'
    cases: list[str] = []
    for _ in range(3000):
        kind = rng.randrange(7)
        if kind == 0:
            cases.append("".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 4200))))
        elif kind == 1:
            cut = rng.randrange(len(good))
            cases.append(good[:cut])
        elif kind == 2:
            chars = list(good)
            for _ in range(rng.randrange(1, 6)):
                chars[rng.randrange(len(chars))] = rng.choice(alphabet)
            cases.append("".join(chars))
        elif kind == 3:
            cases.append(".".join(b64(rng.randbytes(rng.randrange(0, 40))) for _ in range(3)))
        elif kind == 4:
            cases.append("." * rng.randrange(0, 5000))
        elif kind == 5:
            depth = rng.randrange(1, 3000)
            cases.append(f"{b64(b'[' * depth)}.{b64(b'{' * depth)}.{b64(b'x')}")
        else:
            payload = rng.choice(["1e999", "NaN", "[]", "null", '"s"', "{" * 900])
            cases.append(raw_signed(HEADER, payload))
    for case in cases:
        try:
            result = decode(case)
        except jwt.TokenError:
            continue
        assert isinstance(result, jwt.Claims)  # only the untouched good token may pass
