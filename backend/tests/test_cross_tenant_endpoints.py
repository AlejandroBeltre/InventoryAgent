"""S1-06: the production cross-tenant gate. Fails CI for any uncovered or leaky route."""

from __future__ import annotations

import pytest

from tests.harness.endpoints import ALLOWLIST, REGISTRY
from tests.harness.registry import Endpoint, find_coverage_problems
from tests.harness.routes import enumerate_routes
from tests.harness.scenarios import run_all_scenarios
from tests.harness.world import World


def test_every_routed_url_is_registered_or_allowlisted() -> None:
    routes = enumerate_routes("config.urls")
    assert routes, "no routes found: the enumeration itself is broken"
    assert find_coverage_problems(routes, REGISTRY, ALLOWLIST) == []


@pytest.mark.parametrize("endpoint", REGISTRY.endpoints, ids=lambda e: e.url_name)
def test_endpoint_is_cross_tenant_safe(endpoint: Endpoint, world: World) -> None:
    # Empty today (only /health exists, and it is allowlisted); pytest skips an empty
    # parameter set, and the enumeration test above is what guards new routes.
    run_all_scenarios(endpoint, world)
