"""S1-12: name-based ban on the account models outside accounts/ (and tests).

Replaces the S1-07 AST tripwire, which only matched the literal spelling
`Membership.objects` and was evaded by aliasing. The structural guarantee is the
scoped default manager and the service-only write path; this ban keeps other apps
from even importing the account models, so the only surface is accounts.services
and `user.get_active_membership()`.

The detector flags NAMES, so it does not depend on how a name is later used:
imports (any alias), attribute access, bare names, string constants, `type(x.user)`,
`__class__`, and the Django registry lookups.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent

BANNED_NAMES = {
    "Membership",
    "MembershipQuerySet",
    "MembershipManager",
    "OwnAccessManager",
    "get_user_model",
    "bootstrap_membership",
    "service_writes",
    "require_service_write",
}
BANNED_ATTRS = BANNED_NAMES | {
    "User",
    "get_model",
    "get_models",
    "get_app_config",
    "get_app_configs",
    "all_models",
    "app_configs",
    "_default_manager",
    "_base_manager",
    "default_manager",
    "base_manager",
    "managers",
    "managers_map",
    "memberships",
    "own_access",
    "resolve_for",
    "__class__",
    "__subclasses__",
}
BANNED_STRINGS = {
    "Membership",
    "accounts.Membership",
    "accounts.User",
    "accounts.models",
    "accounts.services",
    "accounts._write_guard",
    "get_user_model",
    "memberships",
    "_default_manager",
    "_base_manager",
}
# Whole modules any app may import from, and the service functions it may import.
ALLOWED_MODULES = {"accounts.roles", "accounts.permissions", "accounts.exceptions"}
ALLOWED_SERVICE_NAMES = {
    "create_membership",
    "change_role",
    "set_can_approve_risky",
    "deactivate_membership",
    "reactivate_membership",
}
_USERISH = ("user", "request", "membership", "actor")


def _mentions_userish(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and any(w in sub.id.lower() for w in _USERISH):
            return True
        if isinstance(sub, ast.Attribute) and any(w in sub.attr.lower() for w in _USERISH):
            return True
    return False


def account_ban_offenders(source: str, rel: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "accounts" or module.startswith("accounts."):
                for alias in node.names:
                    if module in ALLOWED_MODULES:
                        continue
                    if module == "accounts.services" and alias.name in ALLOWED_SERVICE_NAMES:
                        continue
                    found.append(f"{rel}:{line} imports {module}.{alias.name}")
            for alias in node.names:
                if alias.name in BANNED_NAMES | {"User"} and not module.startswith("accounts"):
                    found.append(f"{rel}:{line} imports {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "accounts" or alias.name.startswith("accounts."):
                    found.append(f"{rel}:{line} imports {alias.name}")
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            found.append(f"{rel}:{line} name {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in BANNED_ATTRS:
            found.append(f"{rel}:{line} attribute .{node.attr}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in BANNED_STRINGS:
                found.append(f"{rel}:{line} string {node.value!r}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"type", "__import__"}
            and (node.func.id == "__import__" or any(_mentions_userish(a) for a in node.args))
        ):
            found.append(f"{rel}:{line} {node.func.id}(...) on a user object")
    return found


# Files that may use generic model introspection or the user-model setting. Each
# is reviewed infrastructure that never names Membership; adding one needs a reason.
FILE_ALLOWLIST = {
    "config/settings.py",  # AUTH_USER_MODEL and TENANT_EXEMPT_MODELS are label strings
    "tenants/checks.py",  # system checks inspect every model's managers
    "tenants/models.py",  # FK validation resolves related models generically
}


def _sources() -> list[Path]:
    skip = {"tests", "migrations", ".venv", "venv", "__pycache__"}
    return [p for p in BACKEND.rglob("*.py") if not skip & set(p.relative_to(BACKEND).parts)]


def test_account_models_not_used_outside_accounts() -> None:
    offenders: list[str] = []
    for path in _sources():
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith("accounts/") or rel in FILE_ALLOWLIST:
            continue
        offenders += account_ban_offenders(path.read_text(encoding="utf-8"), rel)
    assert offenders == []


EVASIONS = [
    "from accounts.models import Membership",
    "from accounts.models import Membership as M\nM.objects.all()",
    "from accounts.models import User as U\nU.objects.all()",
    "from accounts import models\nmodels.Membership.objects.all()",
    "import accounts.models\naccounts.models.Membership.objects.all()",
    "import accounts.models as am\nam.User.objects.all()",
    "import accounts.models as am\nM = am.Membership\nM.objects.all()",
    "M = Membership\nM.objects.all()",
    "getattr(Membership, 'objects')",
    "import accounts.models as am\ngetattr(am, 'Mem' + 'bership')",
    "from django.contrib.auth import get_user_model\nU = get_user_model()\nV = U\nV.objects.all()",
    "import django.contrib.auth as a\na.get_user_model().objects.all()",
    "from django.apps import apps\napps.get_model('accounts', 'Membership').objects.all()",
    "import django.apps\ndjango.apps.apps.get_model('accounts.User')",
    "from django.apps import apps\nm = apps.all_models['accounts']",
    "type(request.user).objects.all()",
    "type(self.request.user)._default_manager.all()",
    "request.user.__class__.objects.all()",
    "User._meta.default_manager.all()",
    "user._meta.managers_map",
    "u.memberships.all()",
    "x = Membership._base_manager",
    "from accounts.services import bootstrap_membership",
    "from accounts._write_guard import service_writes",
    "from accounts.models import MembershipQuerySet",
    "import importlib\nimportlib.import_module('accounts.models')",
    "__import__('accounts.models')",
    "from accounts.models import *",
    "Membership(user=u, role='admin')",
    "request.user.get_active_membership().own_access",
]


@pytest.mark.parametrize("snippet", EVASIONS)
def test_ban_detects_evasion(snippet: str) -> None:
    assert account_ban_offenders(snippet, "x.py") != [], snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "from accounts.services import create_membership, change_role",
        "from accounts.permissions import require, IsTenantAdmin",
        "from accounts.roles import Action, Role",
        "m = request.user.get_active_membership()",
        "name = type(exc).__name__",
    ],
)
def test_ban_allows_the_service_api(snippet: str) -> None:
    assert account_ban_offenders(snippet, "x.py") == []


def test_allowlisted_files_never_name_membership() -> None:
    for rel in FILE_ALLOWLIST:
        hits = account_ban_offenders((BACKEND / rel).read_text(encoding="utf-8"), rel)
        assert [h for h in hits if "Membership" in h or "membership" in h] == [], rel
