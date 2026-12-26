"""S2-02 security review fixes: F1 public keys, F2 sessions and policy, F5 limits, F6 binding,
F7 no-store, F8 rotation command."""

from __future__ import annotations

import base64
import io
import re
from typing import Any

import pytest
from accounts import mfa, mfa_crypto, tokens
from accounts.models import MfaCredential, RefreshTokenRecord
from accounts.step_up import step_up_permission, step_up_required
from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.urls import reverse
from tenants.context import tenant_context

from tests.auth_helpers import bearer, login, platform_events, refresh
from tests.harness.world import PASSWORD, World
from tests.i18n_tools import BACKEND
from tests.mfa_helpers import authed, begin_with_link, code_for, enable_mfa, mfa_post
from tests.test_auth_settings_and_i18n import GOOD_FERNET_KEY, PROD, settings_run

# ---- F1: public and patterned keys never pass in production ---------------------


def _key(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode()


PATTERNED = {
    "counting up": _key(bytes(range(32))),
    "counting down": _key(bytes(range(31, -1, -1))),
    "step of three": _key(bytes((5 + 3 * i) % 256 for i in range(32))),
    "constant": _key(b"\x41" * 32),
    "repeated 16-byte block": _key(bytes(range(100, 116)) * 2),
    "repeated 8-byte block": _key(bytes([1, 9, 77, 3, 200, 14, 90, 31]) * 4),
}


@pytest.mark.parametrize("name", sorted(settings.MFA_PUBLIC_KEYS))
def test_every_public_key_is_refused_in_production(name: str) -> None:
    out = settings_run({**PROD, "MFA_ENCRYPTION_KEY": name}, "1")
    assert out.returncode != 0 and "MFA_ENCRYPTION_KEY must be set" in out.stderr


def test_the_development_key_is_in_the_public_set_and_is_refused_by_name() -> None:
    assert settings.MFA_DEV_ENCRYPTION_KEY in settings.MFA_PUBLIC_KEYS
    out = settings_run({**PROD, "MFA_ENCRYPTION_KEY": settings.MFA_DEV_ENCRYPTION_KEY}, "1")
    assert out.returncode != 0


@pytest.mark.parametrize("name", sorted(PATTERNED))
def test_patterned_keys_are_refused_in_production(name: str) -> None:
    out = settings_run({**PROD, "MFA_ENCRYPTION_KEY": PATTERNED[name]}, "1")
    assert out.returncode != 0 and "MFA_ENCRYPTION_KEY must be set" in out.stderr


def test_a_public_or_patterned_previous_key_is_refused_too() -> None:
    for bad in (settings.MFA_DEV_ENCRYPTION_KEY, PATTERNED["counting up"]):
        out = settings_run({**PROD, "MFA_PREVIOUS_ENCRYPTION_KEYS": f"m0:{bad}"}, "1")
        assert out.returncode != 0 and "Fernet key as well" in out.stderr


def test_the_development_key_still_works_with_debug_on() -> None:
    out = settings_run({"DJANGO_DEBUG": "1", "MFA_ENCRYPTION_KEY": None}, "s.MFA_ENCRYPTION_KEY")
    assert out.returncode == 0 and out.stdout.strip() == settings.MFA_DEV_ENCRYPTION_KEY


def test_no_fernet_key_literal_in_the_tests_can_pass_production() -> None:
    """A key written in the repository is public. Test keys are generated at run time; any
    literal that looks like one must be named in settings.MFA_PUBLIC_KEYS."""
    pattern = re.compile(r"[\"']([A-Za-z0-9_-]{43}=)[\"']")
    found = set()
    for path in (BACKEND / "tests").rglob("*.py"):
        found |= set(pattern.findall(path.read_text(encoding="utf-8")))
    assert found <= settings.MFA_PUBLIC_KEYS, sorted(found - settings.MFA_PUBLIC_KEYS)


def test_a_freshly_generated_key_passes_production() -> None:
    out = settings_run({**PROD, "MFA_ENCRYPTION_KEY": Fernet.generate_key().decode()}, "1")
    assert out.returncode == 0, out.stderr


# ---- F5: key id and window limits ---------------------


@pytest.mark.parametrize("key_id", ["", "x" * 33, "bad id", "m1!", "é"])
def test_the_key_id_is_validated_at_startup(key_id: str) -> None:
    out = settings_run({**PROD, "MFA_ENCRYPTION_KEY_ID": key_id}, "1")
    assert out.returncode != 0 and "MFA key ids" in out.stderr


def test_a_previous_key_id_is_validated_too() -> None:
    out = settings_run(
        {**PROD, "MFA_PREVIOUS_ENCRYPTION_KEYS": f"{'x' * 33}:{GOOD_FERNET_KEY}"}, "1"
    )
    assert out.returncode != 0


def test_a_32_character_key_id_is_accepted() -> None:
    out = settings_run({**PROD, "MFA_ENCRYPTION_KEY_ID": "k" * 32}, "len(s.MFA_ENCRYPTION_KEY_ID)")
    assert out.returncode == 0 and out.stdout.strip() == "32"


@pytest.mark.parametrize("bad", [0, -1, 60.5, 61, 1000, True, False])
def test_the_step_up_window_has_an_upper_bound(bad: Any) -> None:
    with pytest.raises(ValueError, match="at most 60"):
        step_up_required(bad)
    with pytest.raises(ValueError, match="at most 60"):
        step_up_permission(bad)


def test_the_sixty_minute_window_is_the_limit() -> None:
    step_up_required(60)
    step_up_permission(0.5)


# ---- F6: a sealed secret belongs to one user ---------------------


@pytest.mark.django_db
def test_swapping_two_users_sealed_secrets_fails_to_open(world: World) -> None:
    one, two = world.a.users["buyer"], world.a.users["viewer"]
    enable_mfa(one)
    enable_mfa(two)
    a = MfaCredential.objects.get(user=one)
    b = MfaCredential.objects.get(user=two)
    MfaCredential.objects.filter(pk=a.pk).update(
        secret_encrypted=b.secret_encrypted, key_id=b.key_id
    )
    MfaCredential.objects.filter(pk=b.pk).update(
        secret_encrypted=a.secret_encrypted, key_id=a.key_id
    )
    with pytest.raises(mfa_crypto.MfaCryptoError, match="does not belong"), transaction.atomic():
        mfa.check_code(one, "123456")
    with pytest.raises(mfa_crypto.MfaCryptoError, match="does not belong"), transaction.atomic():
        mfa.check_code(two, "123456")


def test_the_user_id_is_inside_the_authenticated_payload() -> None:
    key_id, sealed = mfa_crypto.seal("JBSWY3DPEHPK3PXP", 5)
    assert mfa_crypto.open_sealed(key_id, sealed, 5) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(mfa_crypto.MfaCryptoError):
        mfa_crypto.open_sealed(key_id, sealed, 6)
    with pytest.raises(mfa_crypto.MfaCryptoError):
        mfa_crypto.open_sealed(key_id, sealed, 55)


# ---- F7: challenge and enrolment responses are not cached ---------------------


@pytest.mark.django_db
def test_challenge_and_enrolment_responses_are_no_store(world: World) -> None:
    buyer = world.a.users["buyer"]
    enable_mfa(buyer)
    verify_needed = login(buyer.email)
    enrol_needed = login(world.a.users["approver"].email)
    for response in (verify_needed, enrol_needed):
        assert response.status_code == 401
        assert response["Cache-Control"] == "no-store" and response["Pragma"] == "no-cache"
    begun = begin_with_link(bearer(enrol_needed.json()["challenge"]), world.a.users["approver"])
    assert begun["Cache-Control"] == "no-store" and begun["Pragma"] == "no-cache"
    secret = begun.json()["secret"]
    done = mfa_post(
        bearer(enrol_needed.json()["challenge"]), "mfa-enroll-confirm", {"code": code_for(secret)}
    )
    assert done["Cache-Control"] == "no-store" and done["Pragma"] == "no-cache"


# ---- F2: sessions and policy ---------------------


def _legacy_family(user: Any) -> tuple[str, RefreshTokenRecord]:
    """A login that never proved a second factor (made before the policy applied)."""
    pair = tokens.issue_token_pair(user)
    return pair.refresh, RefreshTokenRecord.objects.get(family_id=pair.family_id)


@pytest.mark.django_db
def test_refresh_is_refused_for_a_session_without_proof_once_policy_requires_mfa(
    world: World,
) -> None:
    buyer, approver = world.a.users["buyer"], world.a.users["approver"]
    buyer_token, buyer_record = _legacy_family(buyer)
    approver_token, approver_record = _legacy_family(approver)
    other_token, _ = _legacy_family(world.a.users["viewer"])
    from accounts import services

    with tenant_context(world.a.tenant):  # buyer and viewer become required, approver already is
        services.set_require_mfa_for_all(actor=world.a.users["admin"], value=True)
    for token in (buyer_token, approver_token, other_token):
        response = refresh(token)
        assert response.status_code == 401 and response.json()["code"] == "mfa_required_relogin"
    # Nothing was revoked or rotated by the refusal.
    for record in (buyer_record, approver_record):
        record.refresh_from_db()
        assert record.revoked_at is None and record.rotated_at is None
    # A user outside the tenant setting is unaffected.
    other_tenant_token, _ = _legacy_family(world.b.users["buyer"])
    assert refresh(other_tenant_token).status_code == 200


@pytest.mark.django_db
def test_refresh_is_refused_for_a_session_without_proof_when_mfa_is_enabled(world: World) -> None:
    buyer = world.a.users["buyer"]
    token, _ = _legacy_family(buyer)
    enable_mfa(buyer)
    response = refresh(token)
    assert response.status_code == 401 and response.json()["code"] == "mfa_required_relogin"


@pytest.mark.django_db
def test_a_session_that_proved_mfa_keeps_refreshing_and_the_proof_is_carried(
    world: World,
) -> None:
    buyer = world.a.users["buyer"]
    secret = enable_mfa(buyer)
    _, response = authed(buyer.email, PASSWORD, secret)
    cookie = response.cookies["refresh_token"].value
    for _ in range(3):
        rotated = refresh(cookie)
        assert rotated.status_code == 200, rotated.json()
        cookie = rotated.cookies["refresh_token"].value
        # Older records may be purged in time; the newest one must hold the proof itself.
        RefreshTokenRecord.objects.filter(user=buyer, rotated_at__isnull=False).delete()
    assert RefreshTokenRecord.objects.filter(user=buyer, mfa_verified_at__isnull=False).count() == 1
    assert refresh(cookie).status_code == 200


@pytest.mark.django_db
def test_enrolment_with_a_session_ends_the_other_sessions_but_not_this_one(world: World) -> None:
    buyer = world.a.users["buyer"]
    mine = World.client_for(buyer)
    thief = World.client_for(buyer)
    thief_refresh, _ = _legacy_family(buyer)
    secret = mfa_post(mine, "mfa-enroll-begin", {"password": PASSWORD}).json()["secret"]
    assert mfa_post(mine, "mfa-enroll-confirm", {"code": code_for(secret)}).status_code == 200
    assert thief.get(reverse("accounts:me")).status_code == 401
    assert refresh(thief_refresh).status_code == 401
    assert mine.get(reverse("accounts:me")).status_code == 200
    assert mine.get(reverse("accounts:mfa-status")).json()["step_up"]["fresh"] is True
    reasons = set(
        RefreshTokenRecord.objects.filter(revoked_at__isnull=False).values_list(
            "revoked_reason", flat=True
        )
    )
    assert reasons == {"mfa_enrolled"}


@pytest.mark.django_db
def test_forced_enrolment_ends_sessions_made_before_it(world: World) -> None:
    approver = world.a.users["approver"]
    old = World.client_for(approver)  # an old session of the approver
    challenge = bearer(login(approver.email).json()["challenge"])
    secret = begin_with_link(challenge, approver).json()["secret"]
    done = mfa_post(challenge, "mfa-enroll-confirm", {"code": code_for(secret)})
    assert done.status_code == 200
    assert old.get(reverse("accounts:me")).status_code == 401
    assert bearer(done.json()["access_token"]).get(reverse("accounts:me")).status_code == 200


# ---- F8: the rotation command ---------------------


def _rotate_settings(settings_fixture: Any) -> None:
    settings_fixture.MFA_PREVIOUS_ENCRYPTION_KEYS = {"m1": settings_fixture.MFA_ENCRYPTION_KEY}
    settings_fixture.MFA_ENCRYPTION_KEY = Fernet.generate_key().decode()
    settings_fixture.MFA_ENCRYPTION_KEY_ID = "m2"


@pytest.mark.django_db
def test_the_command_is_a_dry_run_by_default_and_apply_moves_the_rows(
    world: World, settings: Any
) -> None:
    secrets_ = [enable_mfa(world.a.users[r]) for r in ("buyer", "viewer")]
    _rotate_settings(settings)
    out = io.StringIO()
    call_command("rotate_mfa_keys", stdout=out)
    assert "2 secret(s) would be re-encrypted" in out.getvalue() and "Dry run" in out.getvalue()
    assert set(MfaCredential.objects.values_list("key_id", flat=True)) == {"m1"}
    assert platform_events("mfa.secrets_reencrypted") == []
    out = io.StringIO()
    call_command("rotate_mfa_keys", "--apply", stdout=out)
    assert "2 secret(s) re-encrypted" in out.getvalue()
    assert set(MfaCredential.objects.values_list("key_id", flat=True)) == {"m2"}
    assert [e.payload for e in platform_events("mfa.secrets_reencrypted")] == [{"count": 2}]
    out = io.StringIO()
    call_command("rotate_mfa_keys", stdout=out)
    assert "0 secret(s)" in out.getvalue()
    printed = out.getvalue()
    for secret in secrets_:
        assert secret not in printed
    assert settings.MFA_ENCRYPTION_KEY not in printed


@pytest.mark.django_db
def test_the_command_never_prints_secrets_or_keys(world: World, settings: Any) -> None:
    secret = enable_mfa(world.a.users["buyer"])
    old_key = settings.MFA_ENCRYPTION_KEY
    _rotate_settings(settings)
    out, err = io.StringIO(), io.StringIO()
    call_command("rotate_mfa_keys", "--apply", stdout=out, stderr=err)
    text = out.getvalue() + err.getvalue()
    assert secret not in text and old_key not in text and settings.MFA_ENCRYPTION_KEY not in text
    row = MfaCredential.objects.get()
    assert row.secret_encrypted not in text


@pytest.mark.django_db
def test_the_command_fails_loudly_when_an_old_key_is_missing(world: World, settings: Any) -> None:
    enable_mfa(world.a.users["buyer"])
    _rotate_settings(settings)
    settings.MFA_PREVIOUS_ENCRYPTION_KEYS = {}
    for args in ((), ("--apply",)):
        with pytest.raises(CommandError, match="could not be opened"):
            call_command("rotate_mfa_keys", *args, stdout=io.StringIO())
    assert set(MfaCredential.objects.values_list("key_id", flat=True)) == {"m1"}
