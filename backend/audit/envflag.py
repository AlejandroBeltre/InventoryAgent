"""Strict boolean parsing for environment flags that guard security controls."""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured

TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def parse_strict_bool(name: str, raw: str) -> bool:
    """Parse a flag, case-insensitively. Any other spelling is a configuration error.

    Never fails open: a typo in a security flag must stop startup, not change behaviour.
    """
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise ImproperlyConfigured(
        f"{name}={raw!r} is not a valid boolean. Use one of "
        f"{sorted(TRUE_VALUES)} or {sorted(FALSE_VALUES)}."
    )
