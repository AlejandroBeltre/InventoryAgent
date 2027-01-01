"""S2-01: production settings fail loudly, emails are normalised once, catalogues are complete."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from accounts.emails import InvalidEmailAddress, clean_email_address, normalize_email_address
from accounts.models import User
from cryptography.fernet import Fernet
from django.conf import settings

from tests.i18n_tools import (
    BACKEND,
    LOCALE_DIR,
    compile_mo,
    is_translated,
    parse_po,
    placeholder_problems,
)

GOOD_KEY = "Zq8vN2mXk4Rt7Yb1Hs6Lw9Pd3Fc5Gj0A"
OLD_KEY = "Qw3rTy7uIo9pAs2dFg5hJk8lZx1cVb4N"
# Generated on every run: a key written in the repository is public (startup refuses it).
GOOD_FERNET_KEY = Fernet.generate_key().decode()
OLD_FERNET_KEY = Fernet.generate_key().decode()
PROD = {
    "DJANGO_DEBUG": "0",
    "DJANGO_SECRET_KEY": "s" * 40,
    "JWT_SIGNING_KEY": GOOD_KEY,
    "FRONTEND_BASE_URL": "https://app.example.test",
    "AUTH_ALLOWED_ORIGINS": "https://app.example.test",
    "AUTH_TRUSTED_PROXY_COUNT": "1",
    "MFA_ENCRYPTION_KEY": GOOD_FERNET_KEY,
}


def settings_run(env: Mapping[str, str | None], expr: str) -> subprocess.CompletedProcess[str]:
    merged = {
        k: v for k, v in os.environ.items() if not k.startswith(("JWT_", "FRONTEND_", "MFA_"))
    }
    for key, value in env.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", f"import config.settings as s; print({expr})"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        env=merged,
    )


def test_production_settings_accept_a_good_configuration() -> None:
    out = settings_run(PROD, "s.AUTH_REFRESH_COOKIE_SECURE, s.JWT_SIGNING_KEY_ID")
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "True k1"


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"JWT_SIGNING_KEY": None}, "JWT_SIGNING_KEY must be set"),
        ({"JWT_SIGNING_KEY": ""}, "JWT_SIGNING_KEY must be set"),
        ({"JWT_SIGNING_KEY": "short"}, "JWT_SIGNING_KEY must be set"),
        ({"JWT_SIGNING_KEY": "a" * 40}, "JWT_SIGNING_KEY must be set"),  # one character: weak
        ({"JWT_SIGNING_KEY": "s" * 40, "DJANGO_SECRET_KEY": "s" * 40}, "must set|weak|differ"),
        (
            {"JWT_PREVIOUS_SIGNING_KEYS": f"k1:{OLD_KEY}"},
            "must not repeat the active key",
        ),
        ({"FRONTEND_BASE_URL": None}, "FRONTEND_BASE_URL must be set"),
        ({"FRONTEND_BASE_URL": "http://app.example.test"}, "must be set and start with https"),
        ({"AUTH_ALLOWED_ORIGINS": None}, "AUTH_ALLOWED_ORIGINS must be set"),
        ({"AUTH_ALLOWED_ORIGINS": ""}, "AUTH_ALLOWED_ORIGINS must be set"),
        ({"AUTH_TRUSTED_PROXY_COUNT": None}, "AUTH_TRUSTED_PROXY_COUNT must be set"),
        ({"AUTH_TRUSTED_PROXY_COUNT": ""}, "non-negative integer"),
        ({"AUTH_TRUSTED_PROXY_COUNT": "-1"}, "non-negative integer"),
        ({"AUTH_TRUSTED_PROXY_COUNT": "one"}, "non-negative integer"),
        ({"JWT_SIGNING_KEY": "abcdefghij" * 4}, "not repetitive"),  # 10 distinct, repeated
        ({"JWT_SIGNING_KEY": "Zq8vN2mXk4Rt7Yb1" * 3}, "not repetitive"),
        ({"JWT_PREVIOUS_SIGNING_KEYS": "k0:a"}, "strength checks"),
        ({"JWT_PREVIOUS_SIGNING_KEYS": f"k0:{'abcdefghij' * 4}"}, "strength checks"),
        ({"JWT_PREVIOUS_SIGNING_KEYS": "nocolon"}, "kid:key"),
    ],
)
def test_production_settings_stop_startup_when_unsafe(
    override: dict[str, str | None], reason: str
) -> None:
    out = settings_run({**PROD, **override}, "1")
    assert out.returncode != 0
    assert "RuntimeError" in out.stderr
    if "|" not in reason:
        assert reason in out.stderr


def test_signing_key_equal_to_the_django_secret_is_refused() -> None:
    out = settings_run({**PROD, "DJANGO_SECRET_KEY": GOOD_KEY}, "1")
    assert out.returncode != 0 and "must differ from DJANGO_SECRET_KEY" in out.stderr


def test_zero_proxies_is_legal_when_set_on_purpose() -> None:
    out = settings_run({**PROD, "AUTH_TRUSTED_PROXY_COUNT": "0"}, "s.AUTH_TRUSTED_PROXY_COUNT")
    assert out.returncode == 0 and out.stdout.strip() == "0"


def test_previous_keys_are_parsed_for_rotation() -> None:
    out = settings_run(
        {**PROD, "JWT_PREVIOUS_SIGNING_KEYS": f"k0:{OLD_KEY}"},
        "sorted(s.JWT_PREVIOUS_SIGNING_KEYS)",
    )
    assert out.stdout.strip() == "['k0']"


def test_debug_gets_a_dev_key_but_never_the_django_secret() -> None:
    assert settings.JWT_SIGNING_KEY and settings.JWT_SIGNING_KEY != settings.SECRET_KEY


@pytest.mark.django_db
def test_signing_key_rotation_end_to_end(settings: Any) -> None:
    from accounts import tokens

    user = User.objects.create_user("rot@example.com", "pw-for-tests-only-1")
    old = tokens.issue_token_pair(user).access
    settings.JWT_PREVIOUS_SIGNING_KEYS = {settings.JWT_SIGNING_KEY_ID: settings.JWT_SIGNING_KEY}
    settings.JWT_SIGNING_KEY = "brand-new-signing-key-for-rotation-test-1"
    settings.JWT_SIGNING_KEY_ID = "k2"
    new = tokens.issue_token_pair(user).access
    assert tokens.authenticate_access(old)[0] == user  # signed by the previous key: still valid
    assert tokens.authenticate_access(new)[0] == user
    settings.JWT_PREVIOUS_SIGNING_KEYS = {}
    with pytest.raises(tokens.TokenRejected):
        tokens.authenticate_access(old)  # the old key was retired


# ---- email normalisation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  A@B.com ", "a@b.com"),
        ("ＡＢＣ@Ｅxample.com", "abc@example.com"),  # fullwidth, NFKC
        ("Ａ@x.com", "a@x.com"),
    ],
)
def test_one_normalisation(raw: str, expected: str) -> None:
    assert normalize_email_address(raw) == expected
    assert clean_email_address(raw) == expected


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", "blank"),
        ("   ", "blank"),
        ("a@b", "shape"),
        ("a@@b.com", "shape"),
        ("@b.com", "shape"),
        ("a@.com", "shape"),
        ("a b@c.com", "forbidden_character"),
        ("a\n@c.com", "forbidden_character"),
        ("a\x00@c.com", "forbidden_character"),
        ("é@c.com", "non_ascii"),
        ("a@münchen.de", "non_ascii"),
        ("a" * 250 + "@c.com", "too_long"),
    ],
)
def test_email_shape_is_refused_with_a_reason_never_repaired(raw: str, reason: str) -> None:
    with pytest.raises(InvalidEmailAddress) as info:
        clean_email_address(raw)
    assert info.value.reason == reason


@pytest.mark.django_db
def test_every_writer_and_reader_uses_the_same_form() -> None:
    user = User.objects.create_user(" ＡＢ@Example.com ", "pw-for-tests-only-1")
    assert user.email == "ab@example.com"
    assert User.objects.get_by_natural_key("ＡＢ@EXAMPLE.com") == user
    with pytest.raises(ValueError, match="valid email"):
        User.objects.create_user("not an email", "pw-for-tests-only-1")


def test_user_locale_choices_match_the_configured_languages() -> None:
    field = User._meta.get_field("locale")
    assert [c[0] for c in field.choices or []] == [code for code, _ in settings.LANGUAGES]
    assert field.default == settings.LANGUAGE_CODE


# ---- catalogues ---------------------------------------------------------------------------------

TRANSLATED_SOURCES = [
    *sorted((BACKEND / "accounts").glob("*.py")),
    *sorted((BACKEND / "catalog").glob("*.py")),
    *sorted((BACKEND / "policies").glob("*.py")),
    *sorted((BACKEND / "history").glob("*.py")),
    *sorted((BACKEND / "imports").glob("*.py")),
    *sorted((BACKEND / "forecasts").glob("*.py")),
    *sorted((BACKEND / "proposals").glob("*.py")),
    *sorted((BACKEND / "alerts").glob("*.py")),
    *sorted((BACKEND / "audit").glob("*.py")),
    BACKEND / "tenants" / "middleware.py",
]
GETTEXT_NAMES = {"gettext", "gettext_lazy", "_", "ngettext"}


def gettext_literals(path: Path) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in GETTEXT_NAMES
            and node.args
        ):
            arg = node.args[0]
            assert isinstance(arg, ast.Constant | ast.JoinedStr), (
                f"{path.name}:{node.lineno} gettext needs a literal"
            )
            if node.func.id == "ngettext":
                # A plural entry's catalogue key is "singular\0plural" (the .mo convention).
                plural = node.args[1]
                assert isinstance(arg, ast.Constant) and isinstance(plural, ast.Constant), (
                    f"{path.name}:{node.lineno} ngettext needs two literals"
                )
                found.append(str(arg.value) + "\0" + str(plural.value))
            elif isinstance(arg, ast.Constant):
                found.append(str(arg.value))
    return found


def test_every_translatable_string_in_the_code_is_in_both_catalogues() -> None:
    literals = {s for path in TRANSLATED_SOURCES for s in gettext_literals(path)}
    assert len(literals) >= 18
    for lang in ("es", "en"):
        catalogue = parse_po((LOCALE_DIR / lang / "LC_MESSAGES" / "django.po").read_text("utf-8"))
        # every form of a plural entry must be translated, not just the first
        missing = sorted(s for s in literals if not is_translated(catalogue.get(s)))
        assert missing == [], f"{lang}: untranslated {missing}"


def test_the_catalogues_have_no_stale_entries_and_keep_placeholders() -> None:
    literals = {s for path in TRANSLATED_SOURCES for s in gettext_literals(path)}
    es = parse_po((LOCALE_DIR / "es" / "LC_MESSAGES" / "django.po").read_text("utf-8"))
    en = parse_po((LOCALE_DIR / "en" / "LC_MESSAGES" / "django.po").read_text("utf-8"))
    assert {k for k in es if k} == literals == {k for k in en if k}
    assert placeholder_problems(es) == [] and placeholder_problems(en) == []


def test_the_committed_mo_files_match_the_po_files() -> None:
    for lang in ("es", "en"):
        base = LOCALE_DIR / lang / "LC_MESSAGES"
        expected = compile_mo(parse_po((base / "django.po").read_text("utf-8")))
        assert (base / "django.mo").read_bytes() == expected, (
            f"{lang}/django.mo is stale: run `python -m tests.i18n_tools`"
        )


def test_the_installed_languages_are_the_catalogues() -> None:
    assert {code for code, _ in settings.LANGUAGES} == {p.name for p in LOCALE_DIR.iterdir()}
