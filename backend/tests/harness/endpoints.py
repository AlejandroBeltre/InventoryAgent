"""The production registry and allowlist. Later tasks add their endpoints here.

Example (S2-03 would add something like):

    REGISTRY.register(
        Endpoint(
            url_name="item-list",
            kind="list",
            model=Item,
            seed=lambda t: Item.objects.create(sku=f"S-{t.slug}", name=f"secret-{t.slug}",
                                               unit_of_measure="ea"),
            marker=lambda o: o.name,
            payload=lambda victim_obj: {"sku": "X1", "name": "x", "unit_of_measure": "ea"},
        )
    )
    REGISTRY.register(Endpoint(url_name="item-detail", kind="detail", ...))
"""

from __future__ import annotations

from core.health import health

from .registry import Allowlist, Registry

REGISTRY = Registry()
ALLOWLIST = Allowlist()

ALLOWLIST.allow(
    "health",
    "Liveness/readiness probe for the platform. Returns only dependency up/down, "
    "touches no tenant data, and must work without authentication.",
    view=health,
)
