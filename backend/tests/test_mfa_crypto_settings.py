"""S2-02: TOTP secrets are sealed at rest; the key, its id and its rotation; startup validation."""

from __future__ import annotations

from typing import Any

import pytest
from accounts import mfa, mfa_crypto
from accounts.models import MfaCredential, User
from audit.models import PlatformAuditEvent
from cryptography.fernet import Fernet

from tests.auth_helpers import platform_events
from tests.mfa_helpers import enable_mfa
from tests.test_auth_settings_and_i18n import (
    GOOD_FERNET_KEY,
    GOOD_KEY,
    OLD_FERNET_KEY,
    PROD,
    settings_run,
)


def test_round_trip_and_the_ciphertext_hides_the_secret() -> None:
    key_id, sealed = mfa_crypto.seal("JBSWY3DPEHPK3PXP", 7)
    assert key_id == "m1" and "JBSWY3DPEHPK3PXP" not in sealed
    assert mfa_crypto.open_sealed(key_id, sealed, 7) == "JBSWY3DPEHPK3PXP"
    assert mfa_crypto.seal("JBSWY3DPEHPK3PXP", 7)[1] != sealed  # a fresh IV every time


@pytest.mark.django_db
def test_the_database_holds_only_ciphertext() -> None:
    user = User.objects.create_user("db@example.com", "pw-for-tests-only-1")
    secret = enable_mfa(user)
    raw = MfaCredential.objects.filter(user=user).values_list("secret_encrypted", flat=True).get()
    assert secret not in raw and secret.lower() not in raw.lower()
    assert raw.startswith("gAAAA")  # a Fernet token


def test_tampered_or_foreign_ciphertext_fails_loudly() -> None:
    key_id, sealed = mfa_crypto.seal("JBSWY3DPEHPK3PXP", 7)
    with pytest.raises(mfa_crypto.MfaCryptoError, match="authentication"):
        mfa_crypto.open_sealed(key_id, sealed[:-4] + "AAAA", 7)
    other = Fernet(Fernet.generate_key()).encrypt(b"x").decode()
    with pytest.raises(mfa_crypto.MfaCryptoError):
        mfa_crypto.open_sealed(key_id, other, 7)
    with pytest.raises(mfa_crypto.MfaCryptoError, match="unknown MFA encryption key id"):
        mfa_crypto.open_sealed("m9", sealed, 7)


def test_key_rotation_reads_old_values_and_seals_new_ones_with_the_new_key(settings: Any) -> None:
    old_id, old_sealed = mfa_crypto.seal("JBSWY3DPEHPK3PXP", 7)
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {old_id: settings.MFA_ENCRYPTION_KEY}
    settings.MFA_ENCRYPTION_KEY = OLD_FERNET_KEY
    settings.MFA_ENCRYPTION_KEY_ID = "m2"
    assert mfa_crypto.open_sealed(old_id, old_sealed, 7) == "JBSWY3DPEHPK3PXP"
    new_id, new_sealed = mfa_crypto.seal("JBSWY3DPEHPK3PXP", 7)
    assert new_id == "m2"
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {}  # the old key is retired
    assert mfa_crypto.open_sealed(new_id, new_sealed, 7) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(mfa_crypto.MfaCryptoError, match="unknown"):
        mfa_crypto.open_sealed(old_id, old_sealed, 7)


@pytest.mark.django_db
def test_reencrypt_all_moves_every_row_to_the_active_key_and_audits_once(settings: Any) -> None:
    users = [
        User.objects.create_user(f"rot{i}@example.com", "pw-for-tests-only-1") for i in range(3)
    ]
    secrets_ = [enable_mfa(u) for u in users]
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {"m1": settings.MFA_ENCRYPTION_KEY}
    settings.MFA_ENCRYPTION_KEY = OLD_FERNET_KEY
    settings.MFA_ENCRYPTION_KEY_ID = "m2"
    assert mfa.reencrypt_all() == 3
    assert set(MfaCredential.objects.values_list("key_id", flat=True)) == {"m2"}
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {}
    for user, secret in zip(users, secrets_, strict=True):
        row = MfaCredential.objects.get(user=user)
        assert mfa_crypto.open_sealed(row.key_id, row.secret_encrypted, user.pk) == secret
    assert mfa.reencrypt_all() == 0
    events = platform_events("mfa.secrets_reencrypted")
    assert [e.payload for e in events] == [{"count": 3}]


# ---- startup validation (production settings) ---------------------------------------------


def test_production_accepts_a_good_mfa_key() -> None:
    out = settings_run(PROD, "s.MFA_ENCRYPTION_KEY_ID")
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "m1"


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"MFA_ENCRYPTION_KEY": None}, "MFA_ENCRYPTION_KEY must be set"),
        ({"MFA_ENCRYPTION_KEY": ""}, "MFA_ENCRYPTION_KEY must be set"),
        ({"MFA_ENCRYPTION_KEY": "short"}, "MFA_ENCRYPTION_KEY must be set"),
        ({"MFA_ENCRYPTION_KEY": "a" * 43 + "="}, "MFA_ENCRYPTION_KEY must be set"),
        ({"MFA_ENCRYPTION_KEY": GOOD_KEY + "!!!!!!!!!!!="}, "MFA_ENCRYPTION_KEY must be set"),
        ({"MFA_ENCRYPTION_KEY": "A" * 43 + "="}, "MFA_ENCRYPTION_KEY must be set"),
        (
            {"MFA_PREVIOUS_ENCRYPTION_KEYS": f"m1:{OLD_FERNET_KEY}"},
            "must not repeat the active key",
        ),
        (
            {"MFA_PREVIOUS_ENCRYPTION_KEYS": f"m0:{GOOD_FERNET_KEY}"},
            "must not repeat the active key",
        ),
        ({"MFA_PREVIOUS_ENCRYPTION_KEYS": "m0:weak"}, "Fernet key as well"),
        ({"MFA_PREVIOUS_ENCRYPTION_KEYS": "nocolon"}, "kid:key"),
    ],
)
def test_production_settings_stop_startup_when_the_mfa_key_is_unsafe(
    override: dict[str, str | None], reason: str
) -> None:
    out = settings_run({**PROD, **override}, "1")
    assert out.returncode != 0 and "RuntimeError" in out.stderr
    assert reason in out.stderr


def test_the_mfa_key_must_differ_from_the_other_keys() -> None:
    out = settings_run({**PROD, "DJANGO_SECRET_KEY": GOOD_FERNET_KEY}, "1")
    assert (
        out.returncode != 0
        and "must differ from DJANGO_SECRET_KEY and JWT_SIGNING_KEY" in out.stderr
    )
    out = settings_run(
        {**PROD, "MFA_ENCRYPTION_KEY": GOOD_FERNET_KEY, "JWT_SIGNING_KEY": GOOD_FERNET_KEY}, "1"
    )
    assert out.returncode != 0 and "must differ" in out.stderr


def test_a_previous_key_is_accepted_for_rotation() -> None:
    out = settings_run(
        {
            **PROD,
            "MFA_ENCRYPTION_KEY": OLD_FERNET_KEY,
            "MFA_PREVIOUS_ENCRYPTION_KEYS": f"m0:{GOOD_FERNET_KEY}",
        },
        "sorted(s.MFA_PREVIOUS_ENCRYPTION_KEYS)",
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "['m0']"


def test_debug_gets_a_development_key_that_is_valid_fernet(settings: Any) -> None:
    Fernet(settings.MFA_ENCRYPTION_KEY.encode())
    assert PlatformAuditEvent is not None  # imported for the audit-model registry
