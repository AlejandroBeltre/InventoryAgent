"""S2-20 (S2-02 finding F12): pin the lock order of accounts/ (see accounts/locking.py).

Every `select_for_update` on the user model must be FOR NO KEY UPDATE (`no_key=True`), because
FOR UPDATE on the user row conflicts with the FOR KEY SHARE that a refresh-token insert takes
through its foreign key, which deadlocks against `rotate_refresh`. This parses the source, so
a new call site anywhere in the backend fails here before it can reach PostgreSQL.
"""

from __future__ import annotations

import ast
import re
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


# ---- S2-20 review F1 and F2 --------------------------------------------------------------

# Every row lock in the backend, by file. A new `select_for_update` or raw `FOR UPDATE/SHARE`
# must be added here in a reviewed change that also states where it sits in the lock order
# (accounts/locking.py) and adds a race test.
ALLOWED_ROW_LOCKS = {
    "accounts/locking.py": 1,  # the user row, FOR NO KEY UPDATE
    # S2-27: failed-login counter rows (rank 3), FOR UPDATE SKIP LOCKED by the summary sweep;
    # no user row is locked after them (users are only read). Race test: test_lockout_races.
    "accounts/login_failures.py": 1,
    "accounts/mfa.py": 6,  # credential, recovery-code rows (rank 3)
    # Membership rows (ordered by pk) and the tenant row. S2-26: the MFA link and reset lock the
    # membership rows and then the user row; nothing locks a membership after a user row.
    "accounts/services.py": 4,
    "accounts/tokens.py": 1,  # token rows (rank 2)
    "catalog/views.py": 1,  # catalog item rows, of=("self",)
    # S2-21: a new purchase locks supplier part, then item, then supplier (all of=("self",),
    # FOR NO KEY UPDATE) before it checks is_active; the catalog update locks one row, so
    # there is no lock cycle. The order is documented in accounts/locking.py. Race test:
    # tests/test_history_api.py::test_the_check_holds_a_row_lock_that_blocks_a_racing_deactivation
    "history/services.py": 3,
    # S2-21: a new or reactivated supplier part locks item, then supplier, FOR NO KEY UPDATE. A
    # part update already holds its own part row first, so the order is part, item, supplier.
    # S2-05: `lock_active_rows` takes the same locks for a bulk load, whole sets in pk order: all
    # supplier parts, then all items, then all suppliers. Race test: tests/test_import_races.py.
    # S4-06: putting an item in a category locks the category after the item, and nothing after it.
    "catalog/services.py": 4,
    # S2-36: the tenant row, FOR NO KEY UPDATE, before an import job is created or queued. Nothing
    # else is locked before it. Race test: tests/test_import_races.py.
    "imports/services.py": 1,
    # S3-07: the same lock on the tenant row before a forecast run is created. Race test:
    # tests/test_forecast_runs.py::test_two_requests_at_the_same_moment_make_one_run.
    "forecasts/runs.py": 1,
    # S4-07: the same lock before proposals are generated, then `lock_active_rows`. Race test:
    # tests/test_proposals.py::test_two_requests_at_the_same_moment_propose_once.
    "proposals/services.py": 1,
    # S5-03: the membership of the approver (accounts/permissions.py), then the tenant row, then the
    # proposal, all FOR NO KEY UPDATE. An approval then calls `lock_active_rows`. Race tests:
    # tests/test_proposal_decisions.py.
    "accounts/permissions.py": 1,
    # S5-08: to mark as ordered, the same rows. Race test: tests/test_order_pdf.py.
    # S5-16: an edit takes the same tenant and proposal rows. Race test: test_proposal_edit.py.
    "proposals/decisions.py": 8,
    # S5-08: the proposal, so that its state stays while the PDF is made. It waits for nothing else.
    "proposals/documents.py": 1,
    # S5-01: the proposals that a new generation cancels, after the tenant row and in pk order, and
    # the one row that changes its state. Race test: tests/test_proposal_states.py.
    "proposals/states.py": 2,
    # S5-02: the same row, before its hash is compared and before its contents change. An edit of
    # the supplier then calls `lock_active_rows`. Race test: tests/test_proposal_approvals.py.
    "proposals/approvals.py": 1,
    "proposals/edits.py": 2,  # S5-06: the tenant row first
    # S2-22: the records support deletes or restores, one model, in pk order. FOR UPDATE on
    # purpose: it must wait for (and block) the FOR KEY SHARE of a racing child insert. It then
    # only reads children, inserts audit rows and, on a restore, takes KEY SHARE on the parents
    # in the order part, item, supplier. See accounts/locking.py.
    "support/services.py": 1,
}
_RAW_LOCK = re.compile(r"\bFOR\s+(NO\s+KEY\s+UPDATE|KEY\s+SHARE|UPDATE|SHARE)\b")


def _rel(path: Path) -> str:
    return str(path.relative_to(BACKEND)).replace("\\", "/")


def test_row_lock_allowlist() -> None:
    found: dict[str, int] = {}
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        count = sum(
            1
            for node in ast.walk(ast.parse(text))
            if isinstance(node, ast.Attribute) and node.attr == "select_for_update"
        )
        for node in ast.walk(ast.parse(text)):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _RAW_LOCK.search(node.value)
                and not _rel(path).startswith("accounts/locking.py")  # docstring prose
            ):
                count += 1
        if count:
            found[_rel(path)] = count
    assert found == ALLOWED_ROW_LOCKS, (
        "the set of row locks changed; review the lock order and update ALLOWED_ROW_LOCKS"
    )


def test_no_select_related_or_of_on_a_locked_queryset_outside_the_allowlist() -> None:
    """`of=` / `select_related` on a locked queryset can lock the joined user row with a full
    FOR UPDATE. The only `of=` is the catalog item lock, on itself."""
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "select_for_update"
            ):
                for kw in node.keywords:
                    if kw.arg == "of":
                        assert _rel(path) in {
                            "catalog/views.py",
                            "history/services.py",
                            "catalog/services.py",
                            "support/services.py",
                        } and ast.unparse(kw.value) == ("('self',)"), (
                            f"{_rel(path)}:{node.lineno} locks joined tables"
                        )


_RANK3_LOCKERS = {"select_for_update", "check_code"}


def test_no_user_row_update_after_rank_3_locks_without_lock_user() -> None:
    """Within one function: an UPDATE of the user row that follows a credential, recovery,
    challenge or token row lock (or `check_code`) must be preceded by `lock_user`."""
    bad: list[str] = []
    for path in (BACKEND / "accounts").glob("*.py"):
        if path.name == "locking.py":
            continue
        for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(fn, ast.FunctionDef):
                continue
            lockers: list[int] = []
            users: list[int] = []
            updates: list[int] = []
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name) and node.func.id == "_lock_user":
                    users.append(node.lineno)  # accounts.mfa's wrapper of locking.lock_user
                    continue
                if not isinstance(node.func, ast.Attribute):
                    continue
                name = node.func.attr
                if name in _RANK3_LOCKERS:
                    lockers.append(node.lineno)
                elif name == "lock_user":
                    users.append(node.lineno)
                elif name == "update" and "User.objects" in ast.unparse(node.func.value):
                    updates.append(node.lineno)
            for line in updates:
                first = min((x for x in lockers if x < line), default=None)
                if first is not None and not any(u < first for u in users):
                    bad.append(f"{_rel(path)}:{line} in {fn.name}")
    assert not bad, f"user row UPDATE after rank 3 locks without lock_user first: {bad}"


def test_the_f1_scanner_flags_the_old_verify_shape() -> None:
    src = (
        "def post(user):\n"
        "    with atomic():\n"
        "        result = mfa.check_code(user, code)\n"
        "        User.objects.filter(pk=user.pk).update(last_login=now)\n"
    )
    fn = ast.parse(src).body[0]
    assert isinstance(fn, ast.FunctionDef)
    lines = {
        n.func.attr: n.lineno
        for n in ast.walk(fn)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert lines["check_code"] < lines["update"]
