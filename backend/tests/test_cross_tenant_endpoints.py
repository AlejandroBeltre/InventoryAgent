"""S1-06: the production cross-tenant gate. Fails CI for any uncovered or leaky route."""

from __future__ import annotations

import ast
from typing import Any

import pytest

from tests.harness.endpoints import ALLOWLIST, REGISTRY
from tests.harness.registry import Endpoint, find_coverage_problems
from tests.harness.routes import enumerate_routes
from tests.harness.scenarios import run_all_scenarios
from tests.harness.world import World


def test_every_routed_url_is_registered_or_allowlisted(settings: Any) -> None:
    # Follow the real setting, never a hard-coded module: a changed ROOT_URLCONF must
    # not let a new URL conf escape the gate.
    routes = enumerate_routes(settings.ROOT_URLCONF)
    assert routes, "no routes found: the enumeration itself is broken"
    assert find_coverage_problems(routes, REGISTRY, ALLOWLIST) == []


@pytest.mark.parametrize("endpoint", REGISTRY.endpoints, ids=lambda e: e.url_name)
def test_endpoint_is_cross_tenant_safe(endpoint: Endpoint, world: World) -> None:
    # Empty today (only /health exists, and it is allowlisted); pytest skips an empty
    # parameter set, and the enumeration test above is what guards new routes.
    run_all_scenarios(endpoint, world)


# Production lists that return every row in one response. Keep this list short.
# S6-05: the audit log export is one file with every event; its queryset has no slice or limit.
UNPAGINATED_LISTS: frozenset[str] = frozenset({"audit:export"})


def test_the_unpaginated_production_lists_are_pinned() -> None:
    """S2-24 review finding 2: the harness cannot tell a complete bare array from one cut at N
    rows, so it takes `unpaginated_reason` on trust. Adding a list here must be a visible change."""
    declared = {e.url_name for e in REGISTRY.endpoints if e.unpaginated_reason}
    assert declared == UNPAGINATED_LISTS, (
        "the production lists registered with an unpaginated_reason changed. Paginate the list, or "
        "update UNPAGINATED_LISTS in a PR where the security agent checks the view's queryset for "
        "a slice or limit"
    )


def _urlconf_offenders(source: str, rel: str) -> list[str]:
    """Any code that could route requests through a different URL conf at runtime."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            names.append(node.arg)
        elif isinstance(node, ast.alias):
            names.append(node.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names.append(node.name)
        for name in names:
            if "urlconf" in name.lower() and name != "ROOT_URLCONF":
                found.append(f"{rel}:{getattr(node, 'lineno', 0)} {name}")
    return found


def test_no_urlconf_swapping_in_production_code() -> None:
    """request.urlconf / set_urlconf would hide routes from the enumeration (tripwire)."""
    from tests.harness.sources import production_sources

    offenders: list[str] = []
    for rel, source in production_sources():
        offenders += _urlconf_offenders(source, rel)
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "request.urlconf = 'x'",
        "set_urlconf('x')",
        "from django.urls import set_urlconf",
        "get_resolver(urlconf='x')",
        "def get_urlconf(r): pass",
    ],
)
def test_urlconf_ban_detects_offenders(snippet: str) -> None:
    assert _urlconf_offenders(snippet, "x.py")


def test_urlconf_ban_allows_the_setting() -> None:
    assert _urlconf_offenders("ROOT_URLCONF = 'config.urls'", "settings.py") == []
