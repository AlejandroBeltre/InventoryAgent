"""Production source files: everything under backend/ except tests, venvs and migrations.

Exclusions are exact: only the top-level `tests`, `.venv` and `venv` directories and
a directory named `migrations` directly containing the file. A module that merely
has a path part called `tests` (for example `accounts/tests/x.py`) IS scanned.
"""

from __future__ import annotations

from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent.parent
_SKIP_TOP = {"tests", ".venv", "venv"}


def is_production(parts: tuple[str, ...]) -> bool:
    if parts[0] in _SKIP_TOP:
        return False
    return not (len(parts) >= 2 and parts[-2] == "migrations")


def production_sources() -> list[tuple[str, str]]:
    """(posix path relative to backend/, source text) for each production module."""
    return [
        (p.relative_to(BACKEND).as_posix(), p.read_text(encoding="utf-8"))
        for p in sorted(BACKEND.rglob("*.py"))
        if is_production(p.relative_to(BACKEND).parts)
    ]
