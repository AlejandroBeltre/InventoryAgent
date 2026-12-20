"""Production source files (everything under backend/ except tests and migrations)."""

from __future__ import annotations

from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent.parent
_SKIP = {"tests", "migrations", ".venv", "venv", "__pycache__"}


def production_sources() -> list[tuple[str, str]]:
    """(posix path relative to backend/, source text) for each production module."""
    return [
        (p.relative_to(BACKEND).as_posix(), p.read_text(encoding="utf-8"))
        for p in sorted(BACKEND.rglob("*.py"))
        if not _SKIP & set(p.relative_to(BACKEND).parts)
    ]
