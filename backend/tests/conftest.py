from __future__ import annotations

import pytest

from tests.harness.world import World, build_world


@pytest.fixture
def world(db: None) -> World:
    """Tenants A and B with one user per role each, an outsider and a superuser."""
    return build_world()
