"""Encryption of TOTP secrets at rest (S2-02).

A TOTP secret is a shared secret: whoever reads it can mint valid codes forever, so it must
not be readable from a database dump. Secrets are sealed with Fernet (AES-128-CBC with
HMAC-SHA-256, authenticated; `cryptography`, Apache-2.0 OR BSD-3-Clause) under
`settings.MFA_ENCRYPTION_KEY`, a key of its own (never the JWT key or Django's SECRET_KEY).

Rotation: every sealed value is stored with the id of the key that sealed it
(`settings.MFA_ENCRYPTION_KEY_ID`). Old keys stay readable through
`settings.MFA_PREVIOUS_ENCRYPTION_KEYS` (decrypt only) until `reencrypt_all` has moved every
row to the active key. An unknown key id or a value that fails authentication raises
`MfaCryptoError`: nothing is guessed, nothing falls back.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


class MfaCryptoError(Exception):
    """A stored secret cannot be opened (unknown key id, wrong key, tampered value)."""


def active_key_id() -> str:
    return str(settings.MFA_ENCRYPTION_KEY_ID)


def _fernet_for(key_id: str) -> Fernet:
    if key_id == active_key_id():
        key = str(settings.MFA_ENCRYPTION_KEY)
    else:
        previous = {str(k): str(v) for k, v in settings.MFA_PREVIOUS_ENCRYPTION_KEYS.items()}
        if key_id not in previous:
            raise MfaCryptoError(f"unknown MFA encryption key id {key_id!r}")
        key = previous[key_id]
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise MfaCryptoError(f"MFA encryption key {key_id!r} is not a valid Fernet key") from exc


def seal(plaintext: str, user_id: int) -> tuple[str, str]:
    """(key id, ciphertext) for `plaintext`, under the active key.

    The payload is `<user_id>:<plaintext>`, so a sealed secret copied onto another user's row
    fails to open (S2-02 review F6). The format has no compatibility path: no data existed
    outside development when it was chosen.
    """
    key_id = active_key_id()
    payload = f"{int(user_id)}:{plaintext}".encode()
    return key_id, _fernet_for(key_id).encrypt(payload).decode("ascii")


def open_sealed(key_id: str, ciphertext: str, user_id: int) -> str:
    try:
        payload = _fernet_for(key_id).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError) as exc:
        raise MfaCryptoError("a stored MFA secret failed authentication") from exc
    owner, sep, plaintext = payload.partition(":")
    if not sep or owner != str(int(user_id)):
        raise MfaCryptoError("a stored MFA secret does not belong to this user")
    return plaintext
