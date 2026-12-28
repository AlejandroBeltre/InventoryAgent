"""S1-12: name-based ban on the account models outside accounts/ (and tests).

Replaces the S1-07 AST tripwire, which only matched the literal spelling
`Membership.objects` and was evaded by aliasing. The structural guarantee is the
scoped default manager and the service-only write path; this ban keeps other apps
from even importing the account models, so the only surface is accounts.services
and `user.get_active_membership()`.

HONEST SCOPE: this is a tripwire against accidents and spelling variants, not a
barrier. A static scan cannot prove absence of a dynamic access. The structural
controls are: the tenant-scoped default manager; related_name="+" on
Membership.user (no User-to-membership joins); PROTECT on the user FK; the
service-only write guards (save, save_base, update, bulk_*, delete); the database
trigger that freezes tenant_id and user_id; and `Membership.own_access` exposing no
queryset. S2-15: the real control is the database trigger from accounts migration 0006,
which refuses INSERT, UPDATE and DELETE on the membership table outside
accounts._write_guard.service_writes() whatever route reached it (see
tests/test_membership_db_enforcement.py). This ban stays a tripwire and may be evaded
by something not yet listed. Also: `QuerySet(Model)` built from a model class obtained
some unlisted way (it is unscoped and unguarded for reads and updates).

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
    "remove_membership",
}
# S5-03: made for the approval endpoints. They only check, and never write.
ALLOWED_STEP_UP_NAMES = {
    "FreshMfa",
    "ensure_step_up",
    "step_up_permission",
    "step_up_required",
}
_USERISH = ("user", "request", "membership", "actor")


def _mentions_userish(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and any(w in sub.id.lower() for w in _USERISH):
            return True
        if isinstance(sub, ast.Attribute) and any(w in sub.attr.lower() for w in _USERISH):
            return True
    return False


# Files that may use generic model introspection or the user-model setting. Each
# is reviewed infrastructure that never names Membership; adding one needs a reason.
FILE_ALLOWLIST = {
    "config/settings.py",  # AUTH_USER_MODEL and TENANT_EXEMPT_MODELS are label strings
    "tenants/checks.py",  # system checks inspect every model's managers
    "tenants/models.py",  # FK validation resolves related models generically
    "audit/models.py",  # append-only guards on its own model
    "audit/services.py",  # generic snapshot and actor check on the user model
    "manage.py",  # Django entry point
    # S2-22: introspects only the client-record models of its own closed RECORD_MODELS list
    # (usage check, parent check, event names); pinned by tests/test_soft_delete.py.
    "support/services.py",
    # S2-18: only parses args and calls accounts.services.bootstrap_first_admin; pinned by
    # tests/test_bootstrap_command.py (imports, calls, no model access).
    "accounts/management/commands/bootstrap_membership.py",
}
# The one public accessor outside code may call on a user object.
ALLOWED_ATTRS = {"get_active_membership"}

# Substring bans: any identifier, attribute, keyword or string containing this.
_SUBSTRINGS = ("membership",)
# Calls that reach the model class or write rows without the managers.
_BANNED_CALL_NAMES = {
    "QuerySet",
    "import_module",
    "import_string",
    "__import__",
    "importlib",
    "_queryset_class",
    "__reduce__",
    "__reduce_ex__",
    # S2-15 / R5: ways to reach a model class or run built code without naming it
    "ContentType",
    "model_class",
    "get_for_model",
    "get_for_models",
    "get_object_for_this_type",
    "eval",
    "exec",
    "compile",
    "globals",
    "locals",
    "attrgetter",
    "methodcaller",
    "itemgetter",
    "__builtins__",
    "__globals__",
    "__dict__",
    "__getattribute__",
    "Manager",
    # S2-18 (F1): reaching a management command (bootstrap_membership) by name building
    "call_command",
    "execute_from_command_line",
    "ManagementUtility",
}
# S2-18 (F1): `django.core.management` (the module) may only be used by manage.py and the
# management command files themselves. Tripwire, like the rest of this ban.
_MANAGEMENT = "django.core.management"
_BANNED_MODULES = {
    "importlib",
    "sys",
    "inspect",
    "gc",
    "ctypes",
    "pickle",
    "builtins",
    "operator",
    "copy",
    "copyreg",
    "weakref",
    "types",
}
_BANNED_META_ATTRS = {"model", "concrete_model", "related_objects", "related_model"}
_DYNAMIC_ACCESS = {"getattr", "setattr", "delattr", "vars"}
_MODEL_NAMES = BANNED_NAMES | {"User"}


def _resolve_relative(rel: str, module: str | None, level: int) -> str:
    package = rel.split("/")[:-1]
    base = package[: max(len(package) - (level - 1), 0)]
    return ".".join([*base, *([module] if module else [])])


def _may_use_management(rel: str) -> bool:
    return rel == "manage.py" or "/management/commands/" in rel


def _management_offenders(tree: ast.AST, rel: str) -> list[str]:
    """Imports of django.core.management and string spellings of it or its entry points."""
    found: list[str] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = {a.name for a in node.names}
            if module == _MANAGEMENT or module.startswith(_MANAGEMENT + "."):
                found.append(f"{rel}:{line} imports {module}")
            elif module == "django.core" and "management" in names:
                found.append(f"{rel}:{line} imports django.core.management")
            elif module == "django" and "core" in names:
                found.append(f"{rel}:{line} imports django.core")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == _MANAGEMENT or alias.name.startswith(_MANAGEMENT + "."):
                    found.append(f"{rel}:{line} imports {alias.name}")
                elif alias.name == "django.core":
                    found.append(f"{rel}:{line} imports django.core")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _MANAGEMENT in node.value or node.value in _MANAGEMENT_NAMES:
                found.append(f"{rel}:{line} string {node.value!r}")
    return found


_MANAGEMENT_NAMES = {"call_command", "execute_from_command_line", "ManagementUtility"}


def account_ban_offenders(source: str, rel: str) -> list[str]:
    found: list[str] = []
    tree = ast.parse(source)
    if not _may_use_management(rel):
        found += _management_offenders(tree, rel)
    docstrings: set[int] = set()
    for scope in ast.walk(tree):
        if isinstance(scope, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = scope.body[0] if scope.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    # `type(exc).__name__` (logging a class name) is the one harmless use of type(x).
    type_name_ok = {
        id(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and n.attr == "__name__" and isinstance(n.value, ast.Call)
    }
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if id(node) in docstrings:
            continue
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = _resolve_relative(rel, node.module, node.level)
            names = {alias.name for alias in node.names}
            from_accounts = module == "accounts" or module.startswith("accounts.")
            if from_accounts:
                for alias in node.names:
                    if alias.name in _MODEL_NAMES or alias.name.startswith("_"):
                        found.append(f"{rel}:{line} imports {module}.{alias.name}")
                    elif module in ALLOWED_MODULES:
                        continue
                    elif module == "accounts.step_up" and alias.name in ALLOWED_STEP_UP_NAMES:
                        continue
                    elif module == "accounts.services" and alias.name in ALLOWED_SERVICE_NAMES:
                        continue
                    else:
                        found.append(f"{rel}:{line} imports {module}.{alias.name}")
            elif module.split(".")[0] in _BANNED_MODULES:
                found.append(f"{rel}:{line} imports {module}")
            elif "accounts" in names and module in {"", "."}:
                found.append(f"{rel}:{line} relative import of accounts")
            for alias in node.names:
                if alias.name in _MODEL_NAMES and not from_accounts:
                    found.append(f"{rel}:{line} imports {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "accounts" or alias.name.startswith("accounts."):
                    found.append(f"{rel}:{line} imports {alias.name}")
                if alias.name.split(".")[0] in _BANNED_MODULES:
                    found.append(f"{rel}:{line} imports {alias.name}")
        elif isinstance(node, ast.Name):
            if node.id in _MODEL_NAMES or node.id in _BANNED_CALL_NAMES:
                found.append(f"{rel}:{line} name {node.id}")
            elif any(w in node.id.lower() for w in _SUBSTRINGS):
                found.append(f"{rel}:{line} name {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr in BANNED_ATTRS or node.attr in _BANNED_CALL_NAMES:
                found.append(f"{rel}:{line} attribute .{node.attr}")
            elif node.attr == "model" and not (
                isinstance(node.value, ast.Name) and node.value.id == "self"
            ):
                found.append(f"{rel}:{line} attribute .model on a non-self object")
            elif node.attr in {"save_base", "_raw_delete", "_update", "_meta"}:
                found.append(f"{rel}:{line} attribute .{node.attr}")
            elif node.attr not in ALLOWED_ATTRS and any(
                w in node.attr.lower() for w in _SUBSTRINGS
            ):
                found.append(f"{rel}:{line} attribute .{node.attr}")
        elif isinstance(node, ast.keyword):
            if node.arg and any(w in node.arg.lower() for w in _SUBSTRINGS):
                found.append(f"{rel}:{line} keyword {node.arg}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value.lower()
            if node.value in BANNED_STRINGS or any(w in text for w in _SUBSTRINGS):
                found.append(f"{rel}:{line} string {node.value!r}")
            elif "accounts" in text and any(w in text for w in ("models", "services", "_write")):
                found.append(f"{rel}:{line} string {node.value!r}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name == "__import__":
                found.append(f"{rel}:{line} __import__(...)")
            elif name == "type" and len(node.args) == 1 and id(node) not in type_name_ok:
                found.append(f"{rel}:{line} type(x) outside accounts/")
            if name in _DYNAMIC_ACCESS and not (
                len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                found.append(f"{rel}:{line} {name}() with a non-literal attribute name")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "vars"
        ):
            found.append(f"{rel}:{line} vars()")
    return found


def _sources() -> list[Path]:
    """Every production file: all of backend/ except backend/tests/ and <app>/migrations/."""
    out: list[Path] = []
    for p in BACKEND.rglob("*.py"):
        parts = p.relative_to(BACKEND).parts
        if parts[0] in {"tests", ".venv", "venv"} or "__pycache__" in parts:
            continue
        if len(parts) >= 3 and parts[1] == "migrations":
            continue
        out.append(p)
    return out


def test_account_models_not_used_outside_accounts() -> None:
    offenders: list[str] = []
    for path in _sources():
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith("accounts/") or rel in FILE_ALLOWLIST:
            continue
        offenders += account_ban_offenders(path.read_text(encoding="utf-8"), rel)
    assert offenders == []


def test_skip_rule_only_exempts_backend_tests_and_app_migrations() -> None:
    sources = {p.relative_to(BACKEND).as_posix() for p in _sources()}
    assert not any(s.startswith("tests/") or "/migrations/" in s for s in sources)
    assert "core/health.py" in sources  # a nested package named tests would NOT be skipped
    parts = Path("pkg/tests/x.py").parts
    assert parts[0] not in {"tests", ".venv", "venv"}


EVASIONS = [
    "from accounts.models import Membership",
    "from accounts.step_up import mfa",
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
    # S1-12 re-review R1/R2
    "m = request.user.get_active_membership()\nC = type(m)\n"
    "C.objects._queryset_class(C).update(role='x')",
    "C.objects._queryset_class(C)",
    "from django.utils.module_loading import import_string\n"
    "import_string('acco' + 'unts.models.Memb' + 'ership')",
    "import sys\nsys.modules['accounts.' + 'models']",
    "from sys import modules",
    "import inspect\ninspect.getmodule(m)",
    "import gc\ngc.get_referrers(m)",
    "qs.model.objects.all()",
    "m.__reduce__()",
    "type(m)",
    # S1-12 security review F4
    "from accounts.permissions import User\nUser.objects.all()",
    "Foo.objects.filter(user__memberships__role='admin')",
    "qs.prefetch_related('user__memberships')",
    "Foo.objects.values('user__memberships__tenant_id')",
    "m = request.user.get_active_membership()\nm.role = 'admin'\nm.save_base()",
    "QuerySet(m._meta.model).update(role='admin')",
    "from django.db.models import QuerySet\nQuerySet(x)",
    "from .. import accounts",
    "from ..accounts import models",
    "importlib.import_module('accounts.' + 'models')",
    "from importlib import import_module\nimport_module(a + b)",
    "getattr(m._meta.model, 'own_' + 'access')",
    "getattr(m, name)",
    "setattr(m, name, 1)",
    "x = request.user.get_active_membership()._meta.concrete_model",
    "Foo.objects.filter(Q(user__memberships__is_active=True))",
    "Foo.objects.filter(**{'user__memberships__role': 'admin'})",
    "Foo.objects.annotate(n=Count('user__memberships'))",
    "Foo.objects.filter(memberships__role='admin')",
    # S2-15 / R5 (security review S1-12 phase 2)
    "from django.contrib.contenttypes.models import ContentType\n"
    "ContentType.objects.get(model='x').model_class()",
    "ct.model_class().objects.all()",
    "ContentType.objects.get_for_model(x)",
    "ct.get_object_for_this_type(pk=1)",
    "from django.db import models\nm = models.Manager()\nm.model = Foo\nm.all().update(a=1)",
    "mgr.model = cls",
    "from django.db.models import Manager\nManager()",
    "eval('Memb' + 'ership')",
    "exec('import accounts.models')",
    "compile('x', 'f', 'exec')",
    "globals()['Mem' + 'bership']",
    "locals()[name]",
    "import operator\noperator.attrgetter('objects')(cls)",
    "from operator import attrgetter\nattrgetter(a)(b)",
    "from operator import methodcaller",
    "import builtins\nbuiltins.eval('1')",
    "from builtins import eval",
    "x.__builtins__",
    "f.__globals__['M']",
    "cls.__dict__['objects']",
    "object.__getattribute__(cls, 'objects')",
    "import copy\ncopy.copy(manager)",
    "from copy import deepcopy",
    "import copyreg",
    "import weakref\nweakref.ref(m)",
    "from weakref import WeakValueDictionary",
    "import types\ntypes.SimpleNamespace()",
    "from types import MethodType",
]

# S2-18 (F1): reaching a management command from a view, including obfuscated forms.
# Checked as a non-command file (core/views.py).
MANAGEMENT_EVASIONS = [
    'from django.core.management import call_command\ncall_command("x")',
    'call_command("bootstrap_" + "member" + "ship", tenant="a", email="b")',
    'import django.core.management as m\nm.call_command("x")',
    "import django.core.management",
    "from django.core import management\nmanagement.call_command('x')",
    "from django.core import management as m",
    "import django.core\ndjango.core.management.call_command('x')",
    "from django import core\ncore.management",
    "from django.core.management.base import BaseCommand",
    "from django.core.management.commands import migrate",
    "import django.core.management.commands.migrate as c",
    "from django.core.management import execute_from_command_line",
    "from django.core.management import ManagementUtility",
    "import importlib\nimportlib.import_module('django.core.management')",
    "import importlib\nimportlib.import_module('django.core.' + 'management')",
    "getattr(mod, 'call_command')('x')",
    "x = 'django.core.management'",
    "mod.call_command('x')",
    "mod.ManagementUtility(argv).execute()",
]


@pytest.mark.parametrize("snippet", MANAGEMENT_EVASIONS)
def test_ban_detects_management_command_reach(snippet: str) -> None:
    assert account_ban_offenders(snippet, "core/views.py") != [], snippet


def test_management_ban_exempts_only_manage_py_and_command_files() -> None:
    src = "from django.core.management import execute_from_command_line"
    assert account_ban_offenders(src, "manage.py") == []
    base = "from django.core.management.base import BaseCommand"
    assert account_ban_offenders(base, "accounts/management/commands/x.py") == []
    assert account_ban_offenders(base, "core/management_helpers.py") != []
    assert account_ban_offenders(base, "core/views.py") != []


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
        "from accounts.services import remove_membership",
        "self.model.objects.all()",
    ],
)
def test_ban_allows_the_service_api(snippet: str) -> None:
    assert account_ban_offenders(snippet, "x.py") == []


def test_allowlisted_files_never_name_membership() -> None:
    for rel in FILE_ALLOWLIST:
        hits = account_ban_offenders((BACKEND / rel).read_text(encoding="utf-8"), rel)
        named = [
            h
            for h in hits
            # the "<path>:<line> " prefix is the file's own name, not its content
            if "embership" in h.removeprefix(rel) and "accounts_membership_one_per_user" not in h
        ]
        assert named == [], rel
