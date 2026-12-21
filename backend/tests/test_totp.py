"""S2-02: RFC 6238 TOTP (standard library), the drift window, the provisioning URI."""

from __future__ import annotations

import base64

import pytest
from accounts import totp

# RFC 6238 appendix B, SHA-1: the ASCII secret "12345678901234567890", 8 digits.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]


@pytest.mark.parametrize(("moment", "expected"), RFC_VECTORS)
def test_rfc6238_sha1_test_vectors(moment: int, expected: str) -> None:
    assert totp.totp_at(RFC_SECRET, moment, digits=8) == expected


def test_rfc4226_hotp_test_vectors() -> None:
    key = b"12345678901234567890"
    expected = ["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583"]
    assert [totp.hotp(key, n) for n in range(8)] == expected


def test_six_digit_codes_are_the_truncated_rfc_values() -> None:
    assert totp.totp_at(RFC_SECRET, 59) == "287082"


def test_drift_window_is_one_step_each_side() -> None:
    now = 1_700_000_015.0
    for offset, accepted in ((-90, False), (-60, False), (-30, True), (0, True), (30, True)):
        code = totp.totp_at(RFC_SECRET, now + offset)
        assert (totp.match_step(RFC_SECRET, code, now) is not None) is accepted, offset
    assert totp.match_step(RFC_SECRET, totp.totp_at(RFC_SECRET, now + 60), now) is None


def test_match_step_names_the_step_that_matched() -> None:
    now = 1_700_000_015.0
    current = totp.step_for(now)
    assert totp.match_step(RFC_SECRET, totp.totp_at(RFC_SECRET, now), now) == current
    assert totp.match_step(RFC_SECRET, totp.totp_at(RFC_SECRET, now - 30), now) == current - 1
    assert totp.match_step(RFC_SECRET, totp.totp_at(RFC_SECRET, now + 30), now) == current + 1


@pytest.mark.parametrize(
    "bad", ["", "12345", "1234567", "12345a", "１２３４５６", " 12345", "+12345"]
)
def test_malformed_codes_never_match(bad: str) -> None:
    assert totp.match_step(RFC_SECRET, bad, 59.0) is None


def test_secrets_are_160_bit_base32_and_unique() -> None:
    secrets_ = {totp.generate_secret() for _ in range(50)}
    assert len(secrets_) == 50
    for secret in secrets_:
        assert len(secret) == 32 and "=" not in secret
        assert len(base64.b32decode(secret)) == 20


def test_provisioning_uri_carries_the_secret_issuer_and_parameters() -> None:
    uri = totp.provisioning_uri("ABCDEFGH", "ana+x@example.com", "Inventory Engine")
    assert uri.startswith("otpauth://totp/Inventory%20Engine%3Aana%2Bx%40example.com?")
    for part in (
        "secret=ABCDEFGH",
        "issuer=Inventory%20Engine",
        "algorithm=SHA1",
        "digits=6",
        "period=30",
    ):
        assert part in uri


def test_negative_counters_are_refused() -> None:
    with pytest.raises(ValueError, match="negative"):
        totp.hotp(b"k", -1)
