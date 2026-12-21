"""S2-20 (S2-02 finding F12): pin the lock order of accounts/ (see accounts/locking.py).

Every `select_for_update` on the user model must be FOR NO KEY UPDATE (`no_key=True`), because
FOR UPDATE on the user row conflicts with the FOR KEY SHARE that a refresh-token insert takes
through its foreign key, which deadlocks against `rotate_refresh`. This parses the source, so
a new call site anywhere in the backend fails here before it can reach PostgreSQL.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
_SKIP = {"tests", "migrations", ".venv", "venv", "node_modules"}


def _sources() -> list[Path]:
    return [p for p in BACKEND.rglob("*.py") if not (_SKIP & set(p.relative_to(BACKEND).parts))]


def _user_lock_calls(tree: ast.AST) -> list[ast.Call]:
    found: list[ast.Call] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "select_for_update"
        ):
            receiver = ast.unparse(node.func.value)
            if "User.objects" in receiver or "get_user_model" in receiver:
                found.append(node)
    return found


def _is_no_key(call: ast.Call) -> bool:
    return any(
        kw.arg == "no_key" and isinstance(kw.value, ast.Constant) and kw.value.value is True
        for kw in call.keywords
    )


def test_every_user_row_lock_is_for_no_key_update() -> None:
    bad: list[str] = []
    total = 0
    for path in _sources():
        for call in _user_lock_calls(ast.parse(path.read_text(encoding="utf-8"))):
            total += 1
            if not _is_no_key(call):
                bad.append(f"{path.relative_to(BACKEND)}:{call.lineno}")
    assert total >= 1, "the scan found no user row lock at all: the test is broken"
    assert not bad, f"select_for_update on the user model without no_key=True: {bad}"


def test_the_only_user_row_lock_is_accounts_locking() -> None:
    """One lock helper (`accounts.locking.lock_user`), so the order is documented in one place."""
    where = {
        str(path.relative_to(BACKEND)).replace("\\", "/")
        for path in _sources()
        if _user_lock_calls(ast.parse(path.read_text(encoding="utf-8")))
    }
    assert where == {"accounts/locking.py"}


def test_the_scanner_flags_a_plain_for_update() -> None:
    """Self-check: the scan really detects the pattern it forbids."""
    bad = ast.parse("User.objects.select_for_update().filter(pk=1)")
    good = ast.parse("User.objects.select_for_update(no_key=True).filter(pk=1)")
    other = ast.parse("RefreshTokenRecord.objects.select_for_update().filter(pk=1)")
    (call,) = _user_lock_calls(bad)
    assert not _is_no_key(call)
    (ok,) = _user_lock_calls(good)
    assert _is_no_key(ok)
    assert _user_lock_calls(other) == []


@pytest.mark.parametrize("name", ["lock_user"])
def test_lock_helper_exists(name: str) -> None:
    from accounts import locking

    assert callable(getattr(locking, name))
